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


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))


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
    return data["sub"]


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


def get_current_user(credentials: HTTPAuthorizationCredentials = Security(security)):
    """
    FastAPI dependency to verify an Auth.js HS256 JWT and return the user_id.
    Requires AUTH_SECRET in the .env file.
    """
    return verify_token(credentials.credentials)
