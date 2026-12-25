import base64
import hashlib
import jwt
import os
import secrets
from datetime import datetime, timedelta, timezone
import bcrypt
from fastapi import HTTPException, Security
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials

security = HTTPBearer()

# Mirrors agent.credentials.KEY_PREFIX; kept here so the common path (a JWT)
# never has to import the database layer.
API_KEY_PREFIX = "emb_sk_"


def get_auth_secret() -> str:
    secret = os.getenv("AUTH_SECRET")
    if not secret:
        raise RuntimeError(
            "AUTH_SECRET is not set. Refusing to start with a guessable default — "
            "set AUTH_SECRET in backend/.env (must match the frontend's AUTH_SECRET)."
        )
    return secret


# bcrypt reads only the first 72 bytes of a password, so two long passwords
# that share them used to match (seen on 2026-12-24: an 89-character password
# let a different one in). Passwords are now SHA-256'd first, base64-encoded
# so no NUL byte can cut them short, and only then bcrypted. Hashes made the
# old way still verify, and are upgraded on the next successful sign-in.
_PREHASHED = "bcrypt-sha256$"
MAX_PASSWORD_CHARS = 256  # well past any real password; bounds the work per request

# The password_hash of an account that signs in with Google only. It is not a
# bcrypt hash, so no password can ever match it.
NO_PASSWORD = "!no-password"


def _prehash(password: str) -> bytes:
    return base64.b64encode(hashlib.sha256(password.encode("utf-8")).digest())


def hash_password(password: str) -> str:
    return _PREHASHED + bcrypt.hashpw(_prehash(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        if password_hash.startswith(_PREHASHED):
            return bcrypt.checkpw(_prehash(password), password_hash[len(_PREHASHED):].encode("utf-8"))
        if password_hash.startswith("$2"):
            return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        pass  # a malformed hash matches nothing
    return False


def needs_rehash(password: str, password_hash: str) -> bool:
    """Whether a verified password should be re-hashed the new way. Only for
    passwords bcrypt saw whole: past 72 bytes the old hash can't tell the real
    password from one sharing its first 72 bytes, and re-hashing whichever
    of them was typed could hand the account to the wrong one."""
    return password_hash.startswith("$2") and len(password.encode("utf-8")) <= 72


_TIMING_DUMMY = hash_password(secrets.token_urlsafe(16))


def spend_password_check_time(password: str) -> None:
    """Do the work of a password check against nothing, so a sign-in for an
    unknown email takes as long as a wrong password does. Otherwise the
    response time alone tells anyone which emails have accounts."""
    verify_password(password, _TIMING_DUMMY)


def verify_token(token: str) -> str:
    """Verify an Auth.js HS256 JWT and return the user_id it identifies.

    Separate from the FastAPI dependency below because WebSocket connections
    authenticate with a frame rather than a request header, and they need the
    same check. Raises HTTPException(401) on anything it can't verify.
    """
    # Headless clients (the CLI, the editor extension) present a long-lived API
    # key instead of a browser-minted JWT. Same dependency, same user_id out.
    if token.startswith(API_KEY_PREFIX):
        from agent.credentials import verify_key
        user_id = verify_key(token)
        if not user_id:
            raise HTTPException(status_code=401, detail="Authentication failed.")
        return user_id

    try:
        data = decode_jwt(token)
    except jwt.PyJWTError as e:
        print(f"JWT Verification failed: {e}")
        raise HTTPException(status_code=401, detail="Authentication failed.")
    # A purpose-made token (an OAuth state, say) travels through URLs and
    # third parties; it must never work as a session.
    if data.get("typ") is not None:
        raise HTTPException(status_code=401, detail="Authentication failed.")
    if _issued_before_password_change(data["sub"], data.get("iat")):
        raise HTTPException(status_code=401, detail="Authentication failed.")
    return data["sub"]


# user_id -> (checked at, password_changed_at as epoch seconds or None).
# Kept briefly so a session check isn't a database read on every request;
# the process that does a reset forgets its entry at once, others within
# PASSWORD_CHANGE_CACHE_SECONDS.
_password_changes: dict = {}
PASSWORD_CHANGE_CACHE_SECONDS = 30


def forget_password_change(user_id: str) -> None:
    _password_changes.pop(user_id, None)


def _issued_before_password_change(user_id: str, iat) -> bool:
    """A session minted before the password last changed is no longer good:
    a reset signs every other device out."""
    import time
    now = time.time()
    cached = _password_changes.get(user_id)
    if cached and now - cached[0] < PASSWORD_CHANGE_CACHE_SECONDS:
        changed = cached[1]
    else:
        try:
            from database import SessionLocal, User
            with SessionLocal() as db:
                row = db.query(User.password_changed_at).filter(User.id == user_id).first()
            changed = row[0].replace(tzinfo=timezone.utc).timestamp() if row and row[0] else None
        except Exception as e:
            # Without the database every request fails anyway; don't add a
            # second, misleading error on top.
            print(f"Password-change check skipped: {type(e).__name__}")
            return False
        _password_changes[user_id] = (now, changed)
    if changed is None:
        return False
    try:
        return iat is None or float(iat) < changed
    except (TypeError, ValueError):
        return True


def decode_jwt(token: str) -> dict:
    """Verify an HS256 token signed with AUTH_SECRET. It must carry an expiry
    and a subject: a token without `exp` would be valid forever, so one that
    ever leaked (one sat in this repo for months) could never be retired
    short of rotating the secret."""
    return jwt.decode(
        token,
        get_auth_secret(),
        algorithms=["HS256"],
        options={"verify_aud": False, "require": ["exp", "sub"]},
        leeway=30,
    )


def mint_purpose_token(user_id: str, purpose: str, minutes: int = 10) -> str:
    """A short-lived token for one job, such as an OAuth `state`. Its `typ`
    claim keeps it from being accepted as a session (see verify_token)."""
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {"sub": user_id, "typ": purpose, "iat": now, "exp": now + timedelta(minutes=minutes),
         "nonce": secrets.token_urlsafe(12)},
        get_auth_secret(),
        algorithm="HS256",
    )


def verify_purpose_token(token: str, purpose: str) -> str:
    """The user id in a purpose token, if it's valid and for this purpose."""
    data = decode_jwt(token)
    if data.get("typ") != purpose:
        raise jwt.InvalidTokenError("wrong token purpose")
    return data["sub"]


async def get_current_user(credentials: HTTPAuthorizationCredentials = Security(security)):
    """
    FastAPI dependency to verify an Auth.js HS256 JWT and return the user_id.
    Requires AUTH_SECRET in the .env file.

    Async on purpose: it records the user as the request's tenant
    (tenancy.py), and a context variable set here, in the request's own task,
    is what the endpoint and everything it starts then see. A sync dependency
    runs in a worker thread whose context is thrown away afterwards.
    """
    from starlette.concurrency import run_in_threadpool
    import tenancy
    user_id = await run_in_threadpool(verify_token, credentials.credentials)
    tenancy.set_user(user_id)
    return user_id
