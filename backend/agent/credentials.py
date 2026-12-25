"""
Credentials for headless clients — the terminal CLI and the editor extension.

The web UI authenticates with a short-lived Auth.js JWT that NextAuth mints in
the browser. A terminal has no browser and no cookie jar, so it needs something
it can hold on disk for months. That's an API key, and this module is how one
gets issued, checked, and revoked.

Issuing happens through a device flow, because the alternative — asking for a
password at a prompt — trains people to type their password into anything that
asks. Instead:

    $ ember login
    Open https://.../cli?code=K4PM-7Q2X and confirm this device.

The CLI holds a device code (secret, never shown); the user confirms a short
user code in a browser they're already signed into; the CLI polls until the
request is approved and receives the key exactly once.
"""

import hashlib
import os
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Optional

from database import SessionLocal, ApiKey, CliAuthRequest

KEY_PREFIX = "emb_sk_"
# Characters a person can read off a screen and type without ambiguity:
# no 0/O, no 1/I/L, no 5/S.
USER_CODE_ALPHABET = "ABCDEFGHJKMNPQRTUVWXYZ2346789"
USER_CODE_GROUPS = 2
USER_CODE_GROUP_LEN = 4

# Short enough that an abandoned request doesn't sit approvable for long,
# long enough to find the browser, sign in, and read the confirmation.
REQUEST_TTL = timedelta(minutes=10)
POLL_INTERVAL_SECONDS = 2
# last_used_at is for "which of these keys is still in use", not an audit log.
# Writing it on every request would double the writes for no added answer.
LAST_USED_RESOLUTION = timedelta(minutes=5)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _new_user_code() -> str:
    groups = [
        "".join(secrets.choice(USER_CODE_ALPHABET) for _ in range(USER_CODE_GROUP_LEN))
        for _ in range(USER_CODE_GROUPS)
    ]
    return "-".join(groups)


def normalize_user_code(code: str) -> str:
    """Accept what a human typed: any case, with or without the dash."""
    cleaned = "".join(c for c in (code or "").upper() if c.isalnum())
    size = USER_CODE_GROUP_LEN
    return "-".join(cleaned[i:i + size] for i in range(0, len(cleaned), size))


# --- API keys ---------------------------------------------------------------

# Keys for AI tools connecting over MCP (agent/mcp_server.py). They are pasted
# into other programs' config files, so they get only the MCP server, never the
# rest of the API: a leaked one can't read chats, change settings or delete the
# account. "mcp_read" can't store, correct or forget anything either.
MCP_SCOPES = ("mcp", "mcp_read")


def issue_key(user_id: str, label: Optional[str] = None, scope: Optional[str] = None) -> str:
    """Mint a key and return it in plaintext. This is the only time it exists
    in readable form anywhere — the caller must hand it straight to its owner."""
    if scope is not None and scope not in MCP_SCOPES:
        raise ValueError(f"unknown key scope: {scope}")
    key = KEY_PREFIX + secrets.token_urlsafe(32)
    with SessionLocal() as db:
        db.add(ApiKey(
            id=f"key-{uuid.uuid4().hex[:12]}",
            user_id=user_id,
            key_hash=_hash(key),
            prefix=key[:len(KEY_PREFIX) + 6],
            label=(label or "")[:120] or None,
            scope=scope,
        ))
        db.commit()
    return key


def lookup_key(key: str) -> Optional[dict]:
    """{"user_id", "scope", "label", "id"} for a live key, or None."""
    with SessionLocal() as db:
        record = db.query(ApiKey).filter(ApiKey.key_hash == _hash(key)).first()
        if record is None or record.revoked_at is not None:
            return None

        now = datetime.utcnow()
        if record.last_used_at is None or now - record.last_used_at > LAST_USED_RESOLUTION:
            record.last_used_at = now
            db.commit()
        return {"user_id": record.user_id, "scope": record.scope, "label": record.label, "id": record.id}


def verify_key(key: str) -> Optional[str]:
    """The user_id this key belongs to, or None if it isn't a live key with
    full access. An MCP key is live but works only on the MCP server."""
    found = lookup_key(key)
    if found is None or found["scope"] is not None:
        return None
    return found["user_id"]


def count_keys(user_id: str, scopes) -> int:
    with SessionLocal() as db:
        return (
            db.query(ApiKey)
            .filter(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None), ApiKey.scope.in_(list(scopes)))
            .count()
        )


def list_keys(user_id: str) -> list[dict]:
    with SessionLocal() as db:
        records = (
            db.query(ApiKey)
            .filter(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
            .order_by(ApiKey.created_at.desc())
            .all()
        )
        return [
            {
                "id": r.id,
                "prefix": r.prefix,
                "label": r.label,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "last_used_at": r.last_used_at.isoformat() if r.last_used_at else None,
                "scope": r.scope,
            }
            for r in records
        ]


def revoke_key(user_id: str, key_id: str) -> bool:
    with SessionLocal() as db:
        record = (
            db.query(ApiKey)
            .filter(ApiKey.id == key_id, ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
            .first()
        )
        if record is None:
            return False
        record.revoked_at = datetime.utcnow()
        db.commit()
        return True


# --- Device flow ------------------------------------------------------------

def _sweep_expired(db) -> None:
    """Expired requests are dead weight and a standing approval target."""
    db.query(CliAuthRequest).filter(CliAuthRequest.expires_at < datetime.utcnow()).delete()


def start_request(label: Optional[str] = None) -> dict:
    """Begin a login. Returns the device code (for the CLI) and the user code
    (for the human). Unauthenticated by necessity — nobody is signed in yet."""
    device_code = secrets.token_urlsafe(32)
    now = datetime.utcnow()

    with SessionLocal() as db:
        _sweep_expired(db)
        # Retry on the vanishingly rare collision rather than hand out a code
        # that's already in play.
        for _ in range(5):
            user_code = _new_user_code()
            if not db.query(CliAuthRequest).filter(CliAuthRequest.user_code == user_code).first():
                break
        else:
            raise RuntimeError("could not allocate a free user code")

        db.add(CliAuthRequest(
            id=f"cli-{uuid.uuid4().hex[:12]}",
            device_code_hash=_hash(device_code),
            user_code=user_code,
            label=(label or "")[:120] or None,
            expires_at=now + REQUEST_TTL,
        ))
        db.commit()

    return {
        "device_code": device_code,
        "user_code": user_code,
        "expires_in": int(REQUEST_TTL.total_seconds()),
        "interval": POLL_INTERVAL_SECONDS,
    }


def describe_request(user_code: str) -> Optional[dict]:
    """What the browser shows before asking the user to confirm."""
    with SessionLocal() as db:
        record = _live_request_by_user_code(db, user_code)
        if record is None:
            return None
        return {
            "user_code": record.user_code,
            "label": record.label,
            "requested_at": record.created_at.isoformat() if record.created_at else None,
            "status": record.status,
        }


def _live_request_by_user_code(db, user_code: str) -> Optional[CliAuthRequest]:
    record = (
        db.query(CliAuthRequest)
        .filter(CliAuthRequest.user_code == normalize_user_code(user_code))
        .first()
    )
    if record is None or record.expires_at < datetime.utcnow():
        return None
    return record


def resolve_request(user_code: str, user_id: str, approve: bool) -> str:
    """Approve or deny from the browser. Returns the resulting status, or
    'unknown' if there's no live request under that code."""
    with SessionLocal() as db:
        record = _live_request_by_user_code(db, user_code)
        if record is None:
            return "unknown"
        # A request that's already been decided doesn't get decided again — that
        # would let a second confirmation re-point a claimed code at someone else.
        if record.status != "pending":
            return record.status

        record.status = "approved" if approve else "denied"
        record.user_id = user_id
        db.commit()
        return record.status


def poll_request(device_code: str) -> dict:
    """The CLI's side. Returns the key exactly once, when first approved."""
    with SessionLocal() as db:
        record = (
            db.query(CliAuthRequest)
            .filter(CliAuthRequest.device_code_hash == _hash(device_code))
            .first()
        )
        if record is None:
            return {"status": "unknown"}
        if record.expires_at < datetime.utcnow():
            db.delete(record)
            db.commit()
            return {"status": "expired"}

        now = datetime.utcnow()
        # Cheap rate limit: a client that ignores the advertised interval gets
        # told to slow down rather than being allowed to hammer the table.
        if record.last_polled_at and (now - record.last_polled_at).total_seconds() < 1:
            return {"status": "slow_down", "interval": POLL_INTERVAL_SECONDS}
        record.last_polled_at = now

        if record.status == "pending":
            db.commit()
            return {"status": "pending", "interval": POLL_INTERVAL_SECONDS}
        if record.status == "denied":
            db.delete(record)
            db.commit()
            return {"status": "denied"}
        if record.status == "claimed":
            # Someone already collected this key. Whoever is asking now either
            # replayed the poll or stole the device code; either way, no key.
            return {"status": "expired"}

        user_id = record.user_id
        label = record.label

        # Claim it with a conditional UPDATE rather than a read-then-write.
        # Two polls arriving together would both see "approved" and both mint a
        # key; only one can win a WHERE status = 'approved'. The row is left
        # behind as claimed (the expiry sweep takes it) so the loser gets a
        # definite answer instead of silence.
        claimed = (
            db.query(CliAuthRequest)
            .filter(CliAuthRequest.id == record.id, CliAuthRequest.status == "approved")
            .update({"status": "claimed"}, synchronize_session=False)
        )
        db.commit()
        if not claimed:
            return {"status": "expired"}

    # Minted only now, so a plaintext key never sits at rest in the database
    # waiting to be collected.
    key = issue_key(user_id, label=label)
    return {"status": "approved", "api_key": key, "user_id": user_id}
