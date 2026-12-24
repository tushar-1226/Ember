"""
Tests for reminders, the morning summary, notifications and Web Push.

A commitment's reminder goes out once, at its time, and never for one that's
done; moving it re-arms it; with reminders off it's marked sent unsent. The
morning summary comes at the user's hour in their own zone, once a day, only
when something is due, and not hours late. The agent's set_reminder reads the
user's local time, reuses a matching commitment instead of duplicating it,
refuses past times, and isn't offered in temporary or time-travel chats.
Push messages are really encrypted for the browser and signed with the
server's key; a device the push service reports gone is forgotten. Endpoints
only touch the caller's own rows.
"""
import asyncio
import base64
import os
import uuid
from datetime import datetime, timedelta

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("AUTH_SECRET", "test-secret-for-reminder-checks-0123")
os.environ.pop("VAPID_PRIVATE_KEY", None)

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
from database import (
    Base, Notification, OpenLoop, PrivacySettings, PushSubscription, ReminderSettings, ServerKey, User,
)
import main
import agent.open_loops as open_loops
import agent.privacy as privacy
import agent.push as push
import agent.reminders as reminders
from agent.auth import get_current_user

FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


SENT = []


async def fake_send(user_id, payload, urgency="normal"):
    SENT.append((user_id, payload, urgency))
    return 1


def run():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[
        User.__table__, OpenLoop.__table__, ReminderSettings.__table__, Notification.__table__,
        PushSubscription.__table__, ServerKey.__table__, PrivacySettings.__table__,
    ])
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, open_loops, privacy, push, reminders):
        mod.SessionLocal = SessionLocal

    def new_user():
        uid = f"u-{uuid.uuid4().hex[:8]}"
        with SessionLocal() as db:
            db.add(User(id=uid, email=f"{uid}@example.com", password_hash="x"))
            db.commit()
        return uid

    def loop_row(loop_id):
        with SessionLocal() as db:
            return db.query(OpenLoop).filter(OpenLoop.id == loop_id).first()

    IST = "Asia/Kolkata"

    print("1. Settings")
    a = new_user()
    check("defaults before anything is saved", reminders.get_settings(a) == reminders.DEFAULTS)
    s = reminders.save_settings(a, timezone=IST, digest_hour=8)
    check("zone and hour saved", s["timezone"] == IST and s["digest_hour"] == 8 and s["enabled"])
    for bad in ({"timezone": "Mars/Olympus"}, {"digest_hour": 24}, {"digest_hour": -1}):
        try:
            reminders.save_settings(a, **bad)
            ok = False
        except ValueError:
            ok = True
        check(f"rejects {bad}", ok)
    with SessionLocal() as db:
        db.query(ReminderSettings).filter_by(user_id=a).update({"last_digest_on": "2026-12-24"})
        db.commit()
    reminders.save_settings(a, digest_hour=9)
    with SessionLocal() as db:
        check("a new hour lets today's summary go out", db.get(ReminderSettings, a).last_digest_on is None)

    print("2. Time zones")
    utc = reminders.to_utc(datetime(2026, 12, 25, 17, 0), IST)
    check("17:00 in Kolkata is 11:30 UTC", utc == datetime(2026, 12, 25, 11, 30))
    check("and back", reminders.from_utc(utc, IST) == datetime(2026, 12, 25, 17, 0))
    check("no zone means UTC", reminders.to_utc(datetime(2026, 1, 1, 5), None) == datetime(2026, 1, 1, 5))

    print("3. The agent's set_reminder")
    now = datetime(2026, 12, 24, 10, 0)  # 15:30 in Kolkata
    out = reminders.set_reminder_for(a, "Call Neha", "2026-12-25T17:00", now=now)
    check("confirms in the user's zone", "Fri 25 Dec, 17:00 (Asia/Kolkata)" in out)
    check("says notifications aren't on for any device", "aren't turned on" in out)
    with SessionLocal() as db:
        loops = db.query(OpenLoop).filter_by(user_id=a).all()
    check("made one commitment", len(loops) == 1 and loops[0].description == "Call Neha")
    check("reminder stored in UTC", loops[0].remind_at == datetime(2026, 12, 25, 11, 30))
    check("due the end of that local day", loops[0].due_at == datetime(2026, 12, 25, 18, 29))
    neha = loops[0].id
    reminders.set_reminder_for(a, "call neha", "2026-12-25T18:00", now=now)
    with SessionLocal() as db:
        loops = db.query(OpenLoop).filter_by(user_id=a).all()
    check("same thing again moves the reminder, no duplicate",
          len(loops) == 1 and loops[0].remind_at == datetime(2026, 12, 25, 12, 30))
    check("refuses a past time", "already passed" in reminders.set_reminder_for(a, "x thing", "2026-12-24T09:00", now=now))
    check("refuses an unreadable time", "Couldn't read" in reminders.set_reminder_for(a, "x thing", "tomorrow 5pm", now=now))
    check("refuses an empty reminder", "Say what" in reminders.set_reminder_for(a, "  ", "2026-12-25T10:00", now=now))
    b = new_user()
    out = reminders.set_reminder_for(b, "Pay rent", "2026-12-25T09:00", now=now)
    check("without a zone it says UTC", "UTC; the user's time zone isn't known yet" in out)
    reminders.save_settings(b, enabled=False)
    out = reminders.set_reminder_for(b, "Water plants", "2026-12-25T09:00", now=now)
    check("tells the model when reminders are off", "switched off" in out)
    reminders.save_settings(b, enabled=True)

    print("4. The sweep sends due reminders once")
    SENT.clear()
    r = asyncio.run(reminders.sweep_once(datetime(2026, 12, 25, 12, 0), send=fake_send))
    # b's two (09:00, read as UTC) are due; Neha's (12:30 UTC) isn't yet.
    check("nothing before its time", all(p[1]["body"] != "Call Neha" for p in SENT))
    check("b's reminders went out", sorted(p[1]["body"] for p in SENT) == ["Pay rent", "Water plants"] and r["reminders"] == 2)
    SENT.clear()
    r = asyncio.run(reminders.sweep_once(datetime(2026, 12, 25, 12, 31), send=fake_send))
    check("Neha's goes out at its time", [p[1]["body"] for p in SENT] == ["Call Neha"] and SENT[0][0] == a)
    check("pushed as urgent, pointing at Commitments", SENT[0][2] == "high" and SENT[0][1]["url"] == "/commitments")
    check("marked sent", loop_row(neha).reminded_at is not None)
    SENT.clear()
    asyncio.run(reminders.sweep_once(datetime(2026, 12, 25, 12, 40), send=fake_send))
    check("not sent twice", SENT == [])
    notes = reminders.list_notifications(a)
    check("kept in the app as unread", notes["unread"] == 1 and notes["items"][0]["body"] == "Call Neha")

    reminders.set_loop_reminder(neha, a, datetime(2026, 12, 26, 3, 0))
    check("moving it re-arms it", loop_row(neha).reminded_at is None)
    open_loops.resolve(neha, "done", a)
    SENT.clear()
    asyncio.run(reminders.sweep_once(datetime(2026, 12, 26, 4, 0), send=fake_send))
    check("a done commitment is never reminded", SENT == [])

    c = new_user()
    reminders.save_settings(c, enabled=False)
    lid = open_loops.add_open_loop("Renew passport", c)
    reminders.set_loop_reminder(lid, c, datetime(2026, 12, 25, 6, 0))
    SENT.clear()
    r = asyncio.run(reminders.sweep_once(datetime(2026, 12, 25, 7, 0), send=fake_send))
    check("reminders off: not sent", SENT == [] and r["skipped"] == 1)
    check("but marked, so no backlog later", loop_row(lid).reminded_at is not None)

    d = new_user()
    reminders.save_settings(d, timezone=IST)
    lid = open_loops.add_open_loop("Send invoice", d)
    reminders.set_loop_reminder(lid, d, datetime(2026, 12, 25, 3, 30))
    SENT.clear()
    asyncio.run(reminders.sweep_once(datetime(2026, 12, 25, 9, 0), send=fake_send))
    check("a late one says when it was for", SENT and SENT[0][1]["title"] == "Reminder, from Fri 25 Dec, 09:00")

    print("5. Morning summary")
    e = new_user()
    reminders.save_settings(e, timezone=IST, digest_hour=9)
    today_end = reminders.to_utc(datetime(2026, 12, 26, 23, 0), IST)
    open_loops.add_open_loop("Submit grant report", e, due_at=today_end)
    open_loops.add_open_loop("Reply to the landlord", e, due_at=datetime(2026, 12, 24, 10, 0))
    open_loops.add_open_loop("Plan the offsite", e, due_at=datetime(2027, 1, 10, 10, 0))
    SENT.clear()
    asyncio.run(reminders.sweep_once(reminders.to_utc(datetime(2026, 12, 26, 8, 50), IST), send=fake_send))
    check("not before the hour", not [p for p in SENT if p[0] == e])
    asyncio.run(reminders.sweep_once(reminders.to_utc(datetime(2026, 12, 26, 9, 5), IST), send=fake_send))
    mine = [p[1] for p in SENT if p[0] == e]
    check("sent at the hour", len(mine) == 1)
    check("title counts today and overdue", mine and mine[0]["title"] == "Commitments: 1 due today, 1 overdue")
    check("lists them, overdue first, not the later one",
          mine and mine[0]["body"] == "Reply to the landlord; Submit grant report")
    asyncio.run(reminders.sweep_once(reminders.to_utc(datetime(2026, 12, 26, 10, 0), IST), send=fake_send))
    check("once a day", len([p for p in SENT if p[0] == e]) == 1)

    f = new_user()
    reminders.save_settings(f, timezone=IST, digest_hour=9)
    open_loops.add_open_loop("Book tickets", f, due_at=datetime(2026, 12, 20, 10, 0))
    SENT.clear()
    asyncio.run(reminders.sweep_once(reminders.to_utc(datetime(2026, 12, 26, 20, 0), IST), send=fake_send))
    check("not hours after the hour", not [p for p in SENT if p[0] == f])
    g = new_user()
    reminders.save_settings(g, timezone=IST, digest_hour=9)
    SENT.clear()
    asyncio.run(reminders.sweep_once(reminders.to_utc(datetime(2026, 12, 26, 9, 30), IST), send=fake_send))
    check("nothing due, nothing sent", not [p for p in SENT if p[0] == g])
    h = new_user()
    reminders.save_settings(h, timezone=IST, digest_enabled=False)
    open_loops.add_open_loop("Overdue thing here", h, due_at=datetime(2026, 12, 20))
    SENT.clear()
    asyncio.run(reminders.sweep_once(reminders.to_utc(datetime(2026, 12, 26, 9, 30), IST), send=fake_send))
    check("summary off, none sent", not [p for p in SENT if p[0] == h])
    check("no zone, no summary (b has overdue items)", not [p for p in SENT if p[0] == b])

    print("6. Notifications")
    for i in range(3):
        reminders.add_notification(g, "test", f"t{i}", "b")
    listed = reminders.list_notifications(g)
    check("newest first, all unread", listed["unread"] == 3 and len(listed["items"]) == 3)
    reminders.mark_read(g, [listed["items"][0]["id"]])
    check("mark one read", reminders.list_notifications(g)["unread"] == 2)
    reminders.mark_read(a, None)
    check("someone else's mark-all doesn't touch these", reminders.list_notifications(g)["unread"] == 2)
    reminders.mark_read(g)
    check("mark all read", reminders.list_notifications(g)["unread"] == 0)

    print("7. Web Push: keys, encryption, signature")
    key = push.public_key()
    raw = base64.urlsafe_b64decode(key + "==")
    check("public key is an uncompressed P-256 point", len(raw) == 65 and raw[0] == 4)
    with SessionLocal() as db:
        check("key pair kept in the database", db.query(ServerKey).count() == 1)
    push._vapid = None
    check("same key after a restart", push.public_key() == key)

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    import http_ece
    import jwt as pyjwt
    from pywebpush import WebPusher

    browser = ec.generate_private_key(ec.SECP256R1())
    browser_pub = browser.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    auth_secret = os.urandom(16)
    b64 = lambda x: base64.urlsafe_b64encode(x).rstrip(b"=").decode()
    sub = {"endpoint": "https://push.example.com/abc", "keys": {"p256dh": b64(browser_pub), "auth": b64(auth_secret)}}
    encoded = WebPusher(sub).encode(b'{"title":"Reminder","body":"Call Neha"}', content_encoding="aes128gcm")
    plain = http_ece.decrypt(encoded["body"], private_key=browser, auth_secret=auth_secret, version="aes128gcm")
    check("the browser can decrypt it", plain == b'{"title":"Reminder","body":"Call Neha"}')
    check("the push service can't read it", b"Call Neha" not in encoded["body"])
    headers = push._vapid_key().sign({"sub": push.VAPID_SUBJECT, "aud": "https://push.example.com",
                                      "exp": int(__import__("time").time()) + 3600})
    token = headers["Authorization"].split("t=")[1].split(",")[0]
    pem = push._vapid_key().public_key.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    claims = pyjwt.decode(token, pem, algorithms=["ES256"], audience="https://push.example.com")
    check("signed with the server's key", claims["sub"] == push.VAPID_SUBJECT)

    print("8. Web Push: sending")
    u = new_user()
    for bad in ("http://push.example.com/x", "file:///etc/passwd", ""):
        try:
            push.subscribe(u, bad, "k", "a")
            ok = False
        except ValueError:
            ok = True
        check(f"rejects endpoint {bad!r}", ok)
    push.subscribe(u, "https://push.example.com/ok", "k1", "a1", "Chrome on Linux")
    push.subscribe(u, "https://push.example.com/gone", "k2", "a2")
    push.subscribe(u, "https://push.example.com/flaky", "k3", "a3")
    statuses = {"https://push.example.com/ok": 201, "https://push.example.com/gone": 410,
                "https://push.example.com/flaky": 500}
    seen = []

    async def fake_send_one(row, payload, urgency):
        seen.append((row["endpoint"], payload, urgency))
        return statuses[row["endpoint"]]

    real_send_one = push._send_one
    push._send_one = fake_send_one
    n = asyncio.run(push.send_to_user(u, {"title": "T", "body": "B"}, "high"))
    push._send_one = real_send_one
    check("counts the device that accepted", n == 1)
    left = {d["label"] for d in push.devices(u)}
    check("forgets the device that's gone, keeps the flaky one", len(push.devices(u)) == 2 and "Chrome on Linux" in left)
    check("urgency passed through", all(s[2] == "high" for s in seen))
    v = new_user()
    push.subscribe(v, "https://push.example.com/ok", "k9", "a9")
    check("a browser that signs in as someone else moves to them",
          not any(d["label"] == "Chrome on Linux" for d in push.devices(u)) and len(push.devices(v)) == 1)
    check("no devices, nothing sent", asyncio.run(push.send_to_user(new_user(), {"t": 1})) == 0)

    print("9. The agent tool")
    import agent.graph as graph

    def names(cfg):
        return {t.name for t in graph.resolve_tools({"configurable": cfg})}

    check("offered in a normal chat", "set_reminder" in names({"user_id": a}))
    check("not in a temporary chat", "set_reminder" not in names({"user_id": a, "temporary": True}))
    check("not when answering as of a past date", "set_reminder" not in names({"user_id": a, "as_of": "2026-01-01"}))
    check("not without a user", "set_reminder" not in names({}))
    check("the model doesn't see the config argument",
          set(graph.set_reminder.tool_call_schema.model_json_schema()["properties"]) == {"what", "when"})

    w = new_user()
    reminders.save_settings(w, timezone=IST)
    target = (datetime.utcnow() + timedelta(days=10)).replace(hour=8, minute=0, second=0, microsecond=0)
    call = {"type": "tool_call", "id": "c1", "name": "set_reminder",
            "args": {"what": "Take medicine", "when": target.strftime("%Y-%m-%dT%H:%M")}}
    result = asyncio.run(graph.set_reminder.ainvoke(call, {"configurable": {"user_id": w, "thread_id": "t-1"}}))
    check("a model's tool call runs with the turn's user id",
          f"Reminder set for {target.strftime('%a %d %b, %H:%M')} (Asia/Kolkata)" in result.content)
    with SessionLocal() as db:
        made = db.query(OpenLoop).filter_by(user_id=w).first()
    check("filed under that chat", made and made.session_id == "t-1" and made.remind_at == target - timedelta(hours=5, minutes=30))

    print("10. Prompt")
    block = reminders.prompt_block(w, now=datetime(2026, 12, 24, 10, 0))
    check("gives the user's local time and zone", "Thursday 24 December 2026, 15:30 (Asia/Kolkata)" in block)
    check("tells the model to ask when there's no time", "ask for one" in block)
    check("commitments list shows the reminder in local time",
          f"[reminder set for {target.strftime('%a %d %b %H:%M')}]" in open_loops.prompt_block(w))
    rows = {p["what"]: p["detail"] for p in privacy.processing()}
    check("Privacy Center explains notifications", "encrypted" in rows.get("Notifications", ""))

    print("11. Endpoints")
    me = {"id": new_user()}
    main.app.dependency_overrides[get_current_user] = lambda: me["id"]
    client = TestClient(main.app)
    real_send = push.send_to_user
    push.send_to_user = fake_send
    try:
        r = client.get("/reminders/settings")
        check("settings read", r.status_code == 200 and r.json()["push_available"] and r.json()["devices"] == [])
        r = client.put("/reminders/settings", json={"timezone": IST, "digest_hour": 7})
        check("settings saved", r.status_code == 200 and r.json()["digest_hour"] == 7 and r.json()["timezone"] == IST)
        check("bad zone is a 400", client.put("/reminders/settings", json={"timezone": "Nowhere/Land"}).status_code == 400)
        check("bad hour is a 400", client.put("/reminders/settings", json={"digest_hour": 30}).status_code == 400)
        check("key served", client.get("/push/key").json()["public_key"] == key)
        sub_body = {"endpoint": "https://push.example.com/me", "keys": {"p256dh": "kk", "auth": "aa"}, "label": "Firefox"}
        r = client.post("/push/subscribe", json=sub_body)
        check("subscribe", r.status_code == 201 and r.json()["devices"][0]["label"] == "Firefox")
        check("http endpoint is a 400",
              client.post("/push/subscribe", json={**sub_body, "endpoint": "http://x/y"}).status_code == 400)
        dev = r.json()["devices"][0]["id"]
        SENT.clear()
        r = client.post("/push/test")
        check("test notification sent and kept", r.status_code == 200 and r.json()["pushed"] == 1 and SENT)
        r = client.get("/notifications")
        check("listed", r.json()["unread"] == 1 and r.json()["items"][0]["kind"] == "test")
        r = client.post("/notifications/read", json={})
        check("mark all read", r.json()["unread"] == 0)

        lid = client.post("/loops", json={"description": "Email the plumber"}).json()["id"]
        r = client.patch(f"/loops/{lid}", json={"remind_at": "2030-05-01T10:00:00Z"})
        check("set a reminder on a commitment", r.status_code == 200 and r.json()["remind_at"] == "2030-05-01T10:00:00Z")
        r = client.patch(f"/loops/{lid}", json={"clear_remind": True})
        check("clear it", r.status_code == 200 and r.json()["remind_at"] is None)

        other = new_user()
        theirs = open_loops.add_open_loop("Their thing to do", other)
        check("can't set a reminder on someone else's commitment",
              client.patch(f"/loops/{theirs}", json={"remind_at": "2030-05-01T10:00:00Z"}).status_code == 404)
        push.subscribe(other, "https://push.example.com/theirs", "k", "a")
        their_dev = push.devices(other)[0]["id"]
        check("can't remove someone else's device", client.delete(f"/push/devices/{their_dev}").status_code == 404)
        check("remove my device", client.delete(f"/push/devices/{dev}").json()["devices"] == [])
        r = client.post("/push/subscribe", json=sub_body)
        r = client.post("/push/unsubscribe", json={"endpoint": sub_body["endpoint"]})
        check("unsubscribe", r.status_code == 200 and r.json()["devices"] == [])
    finally:
        push.send_to_user = real_send
        main.app.dependency_overrides.clear()


if __name__ == "__main__":
    run()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        raise SystemExit(1)
    print("All reminder checks passed.")
