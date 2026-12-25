"""
Web Push: notifications that reach a browser even when Ember isn't open.

A browser that agrees to notifications hands back a subscription: an endpoint
on its vendor's push service (Google's for Chrome, Mozilla's for Firefox) and
two keys. Each message is encrypted with those keys before it leaves here, so
the push service carries it without being able to read it, and signed with
this server's VAPID key, so the service knows it came from the server the
browser subscribed to.

The VAPID pair is made on first use and kept in the server_keys table, so
nothing has to be set up by hand. VAPID_PRIVATE_KEY (PEM) in the environment
wins over the stored one; changing the key invalidates every subscription.
VAPID_SUBJECT is a contact the push services can reach about this server
(mailto: or https:); set it before deploying.

A subscription the push service reports gone (404 or 410: the user revoked
permission, cleared site data or uninstalled the browser) is deleted.
"""

from ids import new_id
import asyncio
import base64
import json
import os
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from database import PushSubscription, ServerKey, SessionLocal

VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", "mailto:ember@example.com")
PUSH_TIMEOUT = float(os.getenv("PUSH_TIMEOUT", "10"))
# How long a push service keeps trying a device that's offline. A reminder a
# day late is still worth having; one a week late isn't.
PUSH_TTL = int(os.getenv("PUSH_TTL", str(24 * 3600)))
MAX_SUBSCRIPTIONS = 20
_KEY_NAME = "vapid_private_pem"

_vapid = None


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _load_or_make_pem() -> bytes:
    env = os.getenv("VAPID_PRIVATE_KEY", "").strip()
    if env:
        return env.replace("\\n", "\n").encode()
    with SessionLocal() as db:
        row = db.query(ServerKey).filter(ServerKey.name == _KEY_NAME).first()
        if row:
            return row.value.encode()
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        key = ec.generate_private_key(ec.SECP256R1())
        pem = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        db.add(ServerKey(name=_KEY_NAME, value=pem.decode()))
        try:
            db.commit()
        except Exception:
            # Another worker made one first: use theirs.
            db.rollback()
            row = db.query(ServerKey).filter(ServerKey.name == _KEY_NAME).first()
            return row.value.encode()
        return pem


def _vapid_key():
    global _vapid
    if _vapid is None:
        from py_vapid import Vapid02

        _vapid = Vapid02.from_pem(_load_or_make_pem())
    return _vapid


def public_key() -> Optional[str]:
    """The key a browser subscribes with (applicationServerKey), or None if
    push can't run here."""
    try:
        from cryptography.hazmat.primitives import serialization

        raw = _vapid_key().public_key.public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        return _b64url(raw)
    except Exception as e:
        print(f"Web Push unavailable: {type(e).__name__}: {e}")
        return None


def _valid_endpoint(endpoint: str) -> bool:
    # Push services are always https. Anything else would turn this server
    # into a way to make requests to arbitrary addresses.
    return endpoint.startswith("https://") and len(endpoint) <= 2000


def subscribe(user_id: str, endpoint: str, p256dh: str, auth: str, label: Optional[str] = None) -> Dict[str, Any]:
    """Save a browser's subscription. The same endpoint signing in as someone
    else moves to them: a browser belongs to whoever is using it now."""
    endpoint = (endpoint or "").strip()
    if not _valid_endpoint(endpoint) or not p256dh or not auth:
        raise ValueError("That isn't a push subscription.")
    if len(p256dh) > 200 or len(auth) > 100:
        raise ValueError("That isn't a push subscription.")
    with SessionLocal() as db:
        row = db.query(PushSubscription).filter(PushSubscription.endpoint == endpoint).first()
        if row is None:
            count = db.query(PushSubscription).filter(PushSubscription.user_id == user_id).count()
            if count >= MAX_SUBSCRIPTIONS:
                oldest = (
                    db.query(PushSubscription)
                    .filter(PushSubscription.user_id == user_id)
                    .order_by(PushSubscription.created_at.asc())
                    .first()
                )
                db.delete(oldest)
            row = PushSubscription(id=new_id(), endpoint=endpoint)
            db.add(row)
        row.user_id = user_id
        row.p256dh = p256dh
        row.auth = auth
        row.label = (label or "")[:80] or None
        db.commit()
        return {"id": row.id, "label": row.label}


def unsubscribe(user_id: str, endpoint: str) -> bool:
    with SessionLocal() as db:
        n = (
            db.query(PushSubscription)
            .filter(PushSubscription.user_id == user_id, PushSubscription.endpoint == endpoint)
            .delete(synchronize_session=False)
        )
        db.commit()
        return n > 0


def remove_device(user_id: str, device_id: str) -> bool:
    with SessionLocal() as db:
        n = (
            db.query(PushSubscription)
            .filter(PushSubscription.user_id == user_id, PushSubscription.id == device_id)
            .delete(synchronize_session=False)
        )
        db.commit()
        return n > 0


def devices(user_id: str) -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        rows = (
            db.query(PushSubscription)
            .filter(PushSubscription.user_id == user_id)
            .order_by(PushSubscription.created_at.desc())
            .all()
        )
        return [
            {
                "id": r.id,
                "label": r.label or "Browser",
                "created_at": r.created_at.isoformat() + "Z" if r.created_at else None,
                "last_sent_at": r.last_sent_at.isoformat() + "Z" if r.last_sent_at else None,
            }
            for r in rows
        ]


def has_devices(user_id: str) -> bool:
    with SessionLocal() as db:
        return db.query(PushSubscription).filter(PushSubscription.user_id == user_id).count() > 0


async def _send_one(row: Dict[str, str], payload: str, urgency: str) -> Optional[int]:
    """Send to one subscription. Returns the HTTP status, or None if the
    request didn't get a response."""
    from pywebpush import WebPushException, webpush_async

    try:
        await webpush_async(
            subscription_info={"endpoint": row["endpoint"], "keys": {"p256dh": row["p256dh"], "auth": row["auth"]}},
            data=payload,
            vapid_private_key=_vapid_key(),
            vapid_claims={"sub": VAPID_SUBJECT},
            ttl=PUSH_TTL,
            timeout=PUSH_TIMEOUT,
            headers={"Urgency": urgency},
        )
        return 201
    except WebPushException as e:
        status = getattr(e, "status_code", None)
        if status is None and e.response is not None:
            status = getattr(e.response, "status", None) or getattr(e.response, "status_code", None)
        return status
    except Exception as e:
        print(f"Push send failed: {type(e).__name__}")
        return None


async def send_to_user(user_id: str, payload: Dict[str, Any], urgency: str = "normal") -> int:
    """Push one notification to every device the user turned it on for.
    Returns how many accepted it. Never raises."""
    try:
        with SessionLocal() as db:
            rows = [
                {"id": r.id, "endpoint": r.endpoint, "p256dh": r.p256dh, "auth": r.auth}
                for r in db.query(PushSubscription).filter(PushSubscription.user_id == user_id).all()
            ]
        if not rows:
            return 0
        body = json.dumps(payload)
        statuses = await asyncio.gather(*(_send_one(r, body, urgency) for r in rows))
        sent, gone = [], []
        for r, status in zip(rows, statuses):
            if status is not None and 200 <= status < 300:
                sent.append(r["id"])
            elif status in (404, 410):
                gone.append(r["id"])
            else:
                print(f"Push to one device returned {status}")
        with SessionLocal() as db:
            if gone:
                db.query(PushSubscription).filter(PushSubscription.id.in_(gone)).delete(synchronize_session=False)
            if sent:
                db.query(PushSubscription).filter(PushSubscription.id.in_(sent)).update(
                    {PushSubscription.last_sent_at: datetime.utcnow()}, synchronize_session=False
                )
            db.commit()
        return len(sent)
    except Exception as e:
        print(f"Push to user failed: {type(e).__name__}: {e}")
        return 0
