"""
Calendars, both ways, through iCal links.

In: the user pastes a calendar's secret iCal address (Google, Outlook,
iCloud, Proton and Fastmail all offer one). Ember fetches it every
SYNC_MINUTES, expands repeating events, and keeps the occurrences from a week
back to two months ahead: title, place, time and who is invited (names only;
an email is kept as a keyed hash, enough to tell two Rahuls apart and to
recognise the user themself, never the address). They show on
Today, in the morning summary and the weekly review, and the chat sees the
next seven days.

Out: a secret link to the user's own feed of commitments (due dates as
all-day events, reminders as timed ones with an alarm), which any calendar
app can subscribe to. Only the token's hash is stored.

Safety. The link is a password to the calendar: it is stored encrypted with
a key derived from AUTH_SECRET (rotating that secret means re-adding feeds;
the feed says so). The server fetches a URL the user typed, so only https is
accepted, every address it resolves to (and every redirect's) must be a
public one, responses are capped in size and time, and redirects are
followed by hand, at most three. (The address is checked when resolved, just
before the request; a DNS server that answers differently a moment later
could still slip past, which is the residual risk.)

Times. Timed events are stored in naive UTC. An all-day event has a date
and no time zone, so it is stored as that date at 00:00 with all_day set,
and compared with the user's local dates. A floating time (no zone in the
file) is read in the user's zone.
"""

from ids import new_id
import asyncio
import base64
import hashlib
import ipaddress
import os
import secrets
import socket
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

from database import CalendarEvent, CalendarExport, CalendarFeed, OpenLoop, SessionLocal

SYNC_MINUTES = float(os.getenv("CALENDAR_SYNC_MINUTES", "30"))
SWEEP_SECONDS = float(os.getenv("CALENDAR_SWEEP_SECONDS", "300"))
FETCH_TIMEOUT = float(os.getenv("CALENDAR_FETCH_TIMEOUT", "20"))
MAX_BYTES = int(os.getenv("CALENDAR_MAX_BYTES", str(5 * 1024 * 1024)))
MAX_FEEDS = 10
MAX_EVENTS = 3000
DAYS_BACK = 7
DAYS_AHEAD = 60
PROMPT_DAYS = 7
PROMPT_EVENTS = 20
MAX_REDIRECTS = 3
MAX_ATTENDEES = 30
# For tests against a local server only. Never set it in production.
ALLOW_PRIVATE = os.getenv("CALENDAR_ALLOW_PRIVATE", "").lower() in {"1", "true", "yes"}


class FeedError(Exception):
    """Something to tell the user, in words they can act on."""


# ---- The link, encrypted ----

def _fernet():
    from cryptography.fernet import Fernet
    from agent.auth import get_auth_secret

    key = hashlib.sha256(b"ember-calendar-feeds:" + get_auth_secret().encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(url: str) -> str:
    return _fernet().encrypt(url.encode()).decode()


def decrypt(token: str) -> str:
    from cryptography.fernet import InvalidToken
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        raise FeedError("The server's key changed since this calendar was added. Remove it and add it again.")


def email_hash(email: str) -> str:
    """A keyed hash of an email: comparable, not reversible without the server key."""
    import hmac
    from agent.auth import get_auth_secret
    key = hashlib.sha256(b"ember-attendees:" + get_auth_secret().encode()).digest()
    return hmac.new(key, email.strip().lower().encode(), hashlib.sha256).hexdigest()[:32]


def _attendee(addr: Any) -> Optional[Dict[str, str]]:
    """Name and email hash of one ATTENDEE or ORGANIZER, or None for a room,
    a resource or someone who declined."""
    params = getattr(addr, "params", {}) or {}
    if str(params.get("CUTYPE", "")).upper() in {"ROOM", "RESOURCE"}:
        return None
    if str(params.get("PARTSTAT", "")).upper() == "DECLINED":
        return None
    raw = str(addr or "")
    email = raw[7:] if raw.lower().startswith("mailto:") else (raw if "@" in raw else "")
    name = " ".join(str(params.get("CN", "") or "").replace('"', "").split())
    if not name or "@" in name:
        # "rahul.mehta@x.com" -> "Rahul Mehta": a guess, but a better one than nothing
        local = (email or name).split("@")[0]
        name = " ".join(w.capitalize() for w in local.replace(".", " ").replace("_", " ").replace("-", " ").split())
    if not name:
        return None
    return {"name": name[:80], "email_hash": email_hash(email) if email else ""}


def attendees_of(ev: Any) -> List[Dict[str, str]]:
    people: List[Dict[str, str]] = []
    seen = set()
    raw = []
    for field in ("ORGANIZER", "ATTENDEE"):
        v = ev.get(field)
        if v is None:
            continue
        raw.extend(v if isinstance(v, list) else [v])
    for addr in raw:
        a = _attendee(addr)
        if not a:
            continue
        ident = a["email_hash"] or a["name"].lower()
        if ident in seen:
            continue
        seen.add(ident)
        people.append(a)
        if len(people) >= MAX_ATTENDEES:
            break
    return people


def occurrence_key(feed_id: str, uid: str, original_start: datetime) -> str:
    """Stable across syncs for one occurrence: the series and its original start."""
    return hashlib.sha256(f"{feed_id}|{uid}|{original_start.isoformat()}".encode()).hexdigest()[:32]


def normalize_url(raw: str) -> str:
    url = (raw or "").strip()
    if url.lower().startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    if len(url) > 2000:
        raise FeedError("That link is too long to be a calendar address.")
    parts = urlparse(url)
    if parts.scheme != "https" or not parts.hostname:
        raise FeedError("Paste the calendar's iCal address: it starts with https:// or webcal://.")
    if parts.username or parts.password:
        raise FeedError("Use the calendar's secret iCal address, not one with a name and password in it.")
    return url


# ---- Fetching, carefully ----

def _public(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast


async def _check_host(host: str, port: int) -> None:
    if ALLOW_PRIVATE:
        return
    try:
        infos = await asyncio.get_running_loop().run_in_executor(
            None, lambda: socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        )
    except socket.gaierror:
        raise FeedError(f"Couldn't find {host}. Check the link.")
    ips = {info[4][0] for info in infos}
    if not ips or not all(_public(ip) for ip in ips):
        raise FeedError("That address isn't on the public internet, so Ember won't fetch it.")


async def fetch(url: str) -> bytes:
    """The calendar file at a user's link. Raises FeedError with a reason."""
    import httpx

    current = url
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(FETCH_TIMEOUT, connect=10.0),
        follow_redirects=False,
        headers={"User-Agent": "Ember-Calendar/1.0", "Accept": "text/calendar, */*;q=0.5"},
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            parts = urlparse(current)
            if parts.scheme != "https" or not parts.hostname:
                raise FeedError("The calendar redirected somewhere that isn't https.")
            await _check_host(parts.hostname, parts.port or 443)
            try:
                async with client.stream("GET", current) as resp:
                    if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
                        current = urljoin(current, resp.headers["location"])
                        continue
                    if resp.status_code in (401, 403, 404, 410):
                        raise FeedError("The calendar refused the link. Check it's the secret iCal address, and that it hasn't been reset.")
                    if resp.status_code != 200:
                        raise FeedError(f"The calendar's server answered {resp.status_code}. Ember will try again later.")
                    size = int(resp.headers.get("content-length") or 0)
                    if size > MAX_BYTES:
                        raise FeedError("That calendar is too large for Ember to read.")
                    chunks, total = [], 0
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        if total > MAX_BYTES:
                            raise FeedError("That calendar is too large for Ember to read.")
                        chunks.append(chunk)
                    return b"".join(chunks)
            except httpx.TimeoutException:
                raise FeedError("The calendar took too long to answer. Ember will try again later.")
            except httpx.HTTPError:
                raise FeedError("Couldn't reach the calendar. Ember will try again later.")
        raise FeedError("The calendar redirected too many times.")


# ---- Reading the file ----

def _tz(user_id: str) -> Optional[str]:
    from agent.reminders import get_settings
    try:
        return get_settings(user_id)["timezone"]
    except Exception:
        return None


def _to_utc(value: datetime, tz_name: Optional[str]) -> datetime:
    from agent.reminders import to_utc
    if value.tzinfo is None:
        return to_utc(value, tz_name)  # floating: the user's own clock
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def parse(data: bytes, tz_name: Optional[str], now: Optional[datetime] = None) -> Tuple[str, List[Dict[str, Any]]]:
    """The calendar's own name and its occurrences inside the window."""
    import icalendar
    import recurring_ical_events
    from agent.reminders import from_utc

    try:
        cal = icalendar.Calendar.from_ical(data)
    except Exception:
        raise FeedError("That link didn't return a calendar. Use the iCal (.ics) address.")
    if cal.name != "VCALENDAR":
        raise FeedError("That link didn't return a calendar. Use the iCal (.ics) address.")
    name = str(cal.get("X-WR-CALNAME") or "").strip()[:80]

    now = now or datetime.utcnow()
    local_now = from_utc(now, tz_name)
    start = (local_now - timedelta(days=DAYS_BACK)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = (local_now + timedelta(days=DAYS_AHEAD)).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        occurrences = recurring_ical_events.of(cal, skip_bad_series=True).between(start, end)
    except Exception:
        raise FeedError("Couldn't read the events in that calendar.")

    out = []
    for ev in occurrences:
        if str(ev.get("STATUS") or "").upper() == "CANCELLED":
            continue
        dtstart = ev.get("DTSTART")
        if dtstart is None:
            continue
        s = dtstart.dt
        e = ev.get("DTEND").dt if ev.get("DTEND") is not None else None
        if e is None and ev.get("DURATION") is not None:
            e = s + ev.get("DURATION").dt
        all_day = not isinstance(s, datetime)
        if all_day:
            e = e if isinstance(e, date) and not isinstance(e, datetime) and e > s else s + timedelta(days=1)
            starts, ends = datetime(s.year, s.month, s.day), datetime(e.year, e.month, e.day)
        else:
            starts = _to_utc(s, tz_name)
            ends = _to_utc(e, tz_name) if isinstance(e, datetime) else starts + timedelta(hours=1)
            if ends < starts:
                ends = starts
        title = (str(ev.get("SUMMARY") or "").strip() or "Busy")[:200]
        uid = str(ev.get("UID") or "").strip()[:200] or "title:" + hashlib.sha256(title.encode()).hexdigest()[:16]
        # A moved occurrence keeps its RECURRENCE-ID: the start it was born with.
        rid = ev.get("RECURRENCE-ID")
        original = rid.dt if rid is not None else s
        if isinstance(original, datetime):
            original = _to_utc(original, tz_name)
        else:
            original = datetime(original.year, original.month, original.day)
        out.append({
            "title": title,
            "location": (str(ev.get("LOCATION") or "").strip()[:200] or None),
            "starts_at": starts,
            "ends_at": ends,
            "all_day": all_day,
            "uid": uid,
            "original_start": original,
            "attendees": attendees_of(ev),
        })
        if len(out) >= MAX_EVENTS:
            break
    out.sort(key=lambda x: x["starts_at"])
    return name, out


# ---- Feeds ----

def _serialize_feed(f: CalendarFeed) -> Dict[str, Any]:
    return {
        "id": f.id,
        "label": f.label,
        "host": f.host,
        "last_synced_at": f.last_synced_at.isoformat() + "Z" if f.last_synced_at else None,
        "last_error": f.last_error,
        "event_count": f.event_count or 0,
    }


def list_feeds(user_id: str) -> List[Dict[str, Any]]:
    with SessionLocal() as db:
        rows = db.query(CalendarFeed).filter(CalendarFeed.user_id == user_id).order_by(CalendarFeed.created_at).all()
        return [_serialize_feed(f) for f in rows]


def _store_events(db, user_id: str, feed_id: str, events: List[Dict[str, Any]]) -> None:
    from database import User
    db.query(CalendarEvent).filter(CalendarEvent.feed_id == feed_id).delete(synchronize_session=False)
    user = db.query(User).filter(User.id == user_id).first()
    me = email_hash(user.email) if user and user.email else None
    seen = set()
    for e in events:
        e = dict(e)
        uid = e.pop("uid")
        key = occurrence_key(feed_id, uid, e.pop("original_start"))
        if key in seen:
            continue  # a broken feed can repeat an occurrence
        seen.add(key)
        people = [a for a in e.pop("attendees", []) if not (me and a["email_hash"] == me)]
        db.add(CalendarEvent(id=new_id(), user_id=user_id, feed_id=feed_id, occurrence_key=key,
                             uid=uid, attendees=people or None, **e))


async def add_feed(user_id: str, url: str, label: Optional[str] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Check the link works, then keep it. Raises FeedError."""
    url = normalize_url(url)
    with SessionLocal() as db:
        existing = db.query(CalendarFeed).filter(CalendarFeed.user_id == user_id).all()
        if len(existing) >= MAX_FEEDS:
            raise FeedError(f"Ember can follow up to {MAX_FEEDS} calendars.")
        for f in existing:
            try:
                same = decrypt(f.url_encrypted) == url
            except FeedError:
                same = False  # unreadable under the current key: can't be compared
            if same:
                raise FeedError("That calendar is already added.")
    data = await fetch(url)
    name, events = parse(data, _tz(user_id), now)
    now = now or datetime.utcnow()
    with SessionLocal() as db:
        feed = CalendarFeed(
            id=new_id(), user_id=user_id,
            label=((label or "").strip()[:80] or name or urlparse(url).hostname),
            host=urlparse(url).hostname, url_encrypted=encrypt(url),
            last_synced_at=now, event_count=len(events), created_at=now,
        )
        db.add(feed)
        _store_events(db, user_id, feed.id, events)
        db.commit()
        return _serialize_feed(feed)


async def sync_feed(feed_id: str, user_id: Optional[str] = None, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """Fetch one feed again. A failure is recorded on the feed, and the
    events from the last good sync are kept."""
    with SessionLocal() as db:
        q = db.query(CalendarFeed).filter(CalendarFeed.id == feed_id)
        if user_id:
            q = q.filter(CalendarFeed.user_id == user_id)
        feed = q.first()
        if not feed:
            return None
        owner, encrypted = feed.user_id, feed.url_encrypted
    now = now or datetime.utcnow()
    try:
        _, events = parse(await fetch(decrypt(encrypted)), _tz(owner), now)
        error = None
    except FeedError as e:
        events, error = None, str(e)
    except Exception as e:
        events, error = None, "Couldn't read the calendar. Ember will try again later."
        print(f"Calendar sync failed: {type(e).__name__}: {e}")
    with SessionLocal() as db:
        feed = db.query(CalendarFeed).filter(CalendarFeed.id == feed_id).first()
        if not feed:
            return None  # removed while it was syncing
        feed.last_synced_at = now
        feed.last_error = error
        if events is not None:
            feed.event_count = len(events)
            _store_events(db, owner, feed.id, events)
        db.commit()
        return _serialize_feed(feed)


def remove_feed(user_id: str, feed_id: str) -> bool:
    with SessionLocal() as db:
        n = db.query(CalendarFeed).filter(CalendarFeed.id == feed_id, CalendarFeed.user_id == user_id).delete(
            synchronize_session=False
        )
        db.query(CalendarEvent).filter(CalendarEvent.feed_id == feed_id, CalendarEvent.user_id == user_id).delete(
            synchronize_session=False
        )
        db.commit()
        return n > 0


async def sync_due(now: Optional[datetime] = None) -> int:
    now = now or datetime.utcnow()
    cutoff = now - timedelta(minutes=SYNC_MINUTES)
    with SessionLocal() as db:
        ids = [
            f.id for f in db.query(CalendarFeed).filter(
                CalendarFeed.enabled.isnot(False),
                (CalendarFeed.last_synced_at.is_(None)) | (CalendarFeed.last_synced_at < cutoff),
            ).all()
        ]
    for feed_id in ids:
        await sync_feed(feed_id, now=now)
    return len(ids)


async def calendar_background_task() -> None:
    """Started from main.py's lifespan."""
    while True:
        try:
            await sync_due()
        except Exception as e:
            print(f"Calendar sweep failed: {type(e).__name__}: {e}")
        await asyncio.sleep(SWEEP_SECONDS)


# ---- Reading events back ----

def _local(user_id: str, now: Optional[datetime] = None) -> Tuple[datetime, Optional[str]]:
    from agent.reminders import from_utc
    tz_name = _tz(user_id)
    return from_utc(now or datetime.utcnow(), tz_name), tz_name


def events_between(user_id: str, local_start: date, local_end: date) -> List[Dict[str, Any]]:
    """Events overlapping the user's local days [local_start, local_end),
    each with its local start, soonest first."""
    from agent.reminders import from_utc, to_utc

    tz_name = _tz(user_id)
    s_local, e_local = datetime(local_start.year, local_start.month, local_start.day), datetime(local_end.year, local_end.month, local_end.day)
    s_utc, e_utc = to_utc(s_local, tz_name), to_utc(e_local, tz_name)
    with SessionLocal() as db:
        rows = db.query(CalendarEvent).filter(
            CalendarEvent.user_id == user_id,
            (
                (CalendarEvent.all_day.is_(False) & (CalendarEvent.starts_at < e_utc) & (CalendarEvent.ends_at > s_utc))
                | (CalendarEvent.all_day.is_(True) & (CalendarEvent.starts_at < e_local) & (CalendarEvent.ends_at > s_local))
            ),
        ).all()
        feeds = {f.id: f.label for f in db.query(CalendarFeed).filter(CalendarFeed.user_id == user_id).all()}
    out = []
    for r in rows:
        local_start_dt = r.starts_at if r.all_day else from_utc(r.starts_at, tz_name)
        local_end_dt = r.ends_at if r.all_day else from_utc(r.ends_at, tz_name)
        out.append({
            "id": r.id,
            "title": r.title,
            "location": r.location,
            "all_day": bool(r.all_day),
            "day": max(local_start_dt.date(), local_start).isoformat(),
            "start_local": local_start_dt.isoformat(),
            "end_local": local_end_dt.isoformat(),
            "time": None if r.all_day else local_start_dt.strftime("%H:%M"),
            "calendar": feeds.get(r.feed_id),
            "key": r.occurrence_key,
            "attendees": [a["name"] for a in (r.attendees or [])],
        })
    # All-day ones first within a day, then by time.
    out.sort(key=lambda e: (e["day"], not e["all_day"], e["start_local"], e["title"]))
    return out


def agenda(user_id: str, days: int = 1, now: Optional[datetime] = None) -> Dict[str, Any]:
    local, tz_name = _local(user_id, now)
    today = local.date()
    return {
        "today": today.isoformat(),
        "timezone": tz_name,
        "events": events_between(user_id, today, today + timedelta(days=max(1, min(days, 31)))),
        "feeds": len(list_feeds(user_id)),
    }


def _describe(e: Dict[str, Any]) -> str:
    when = "all day" if e["all_day"] else e["time"]
    place = f" ({e['location']})" if e["location"] else ""
    return f"{when} {e['title']}{place}"


def today_line(user_id: str, now: Optional[datetime] = None, limit: int = 4) -> Optional[Tuple[int, str]]:
    """For the morning summary: how many events today, and the first few."""
    local, _ = _local(user_id, now)
    events = [e for e in events_between(user_id, local.date(), local.date() + timedelta(days=1))
              if e["day"] == local.date().isoformat()]
    if not events:
        return None
    text = "; ".join(_describe(e) for e in events[:limit])
    if len(events) > limit:
        text += f"; and {len(events) - limit} more"
    return len(events), text


def prompt_block(user_id: Optional[str], now: Optional[datetime] = None) -> str:
    """The next seven days of the user's calendar, in their local time."""
    if not user_id:
        return ""
    local, tz_name = _local(user_id, now)
    events = events_between(user_id, local.date(), local.date() + timedelta(days=PROMPT_DAYS))
    events = [e for e in events if e["all_day"] or e["end_local"] > local.isoformat()][:PROMPT_EVENTS]
    if not events:
        return ""
    lines, current = [], None
    for e in events:
        if e["day"] != current:
            current = e["day"]
            lines.append(date.fromisoformat(current).strftime("%A %d %B") + ":")
        lines.append("  - " + _describe(e))
    zone = tz_name or "UTC"
    return (
        f"\n\n--- THE USER'S CALENDAR, NEXT {PROMPT_DAYS} DAYS (their local time, {zone}) ---\n"
        + "\n".join(lines)
        + "\n--- END CALENDAR ---\n"
        "From calendars the user connected. Use it for questions about their schedule and when planning; "
        "you can't add or change events. Don't recite it unprompted.\n"
    )


# ---- The commitments feed, out ----

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def export_enabled(user_id: str) -> bool:
    with SessionLocal() as db:
        return db.query(CalendarExport).filter(CalendarExport.user_id == user_id).count() > 0


def create_export(user_id: str) -> str:
    """A new secret token for the user's feed; any older link stops working."""
    token = secrets.token_urlsafe(32)
    with SessionLocal() as db:
        row = db.query(CalendarExport).filter(CalendarExport.user_id == user_id).first()
        if row is None:
            row = CalendarExport(user_id=user_id)
            db.add(row)
        row.token_hash = _hash(token)
        row.created_at = datetime.utcnow()
        db.commit()
    return token


def disable_export(user_id: str) -> bool:
    with SessionLocal() as db:
        n = db.query(CalendarExport).filter(CalendarExport.user_id == user_id).delete(synchronize_session=False)
        db.commit()
        return n > 0


def user_for_token(token: str) -> Optional[str]:
    if not token or len(token) > 100:
        return None
    with SessionLocal() as db:
        row = db.query(CalendarExport).filter(CalendarExport.token_hash == _hash(token)).first()
        return row.user_id if row else None


def _ics_text(value: str) -> str:
    return (value or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545: lines over 75 octets continue on the next, indented."""
    raw = line.encode()
    if len(raw) <= 75:
        return line
    parts, chunk = [], b""
    for ch in line:
        b = ch.encode()
        if len(chunk) + len(b) > (75 if not parts else 74):
            parts.append(chunk.decode())
            chunk = b""
        chunk += b
    parts.append(chunk.decode())
    return "\r\n ".join(parts)


def build_ics(user_id: str, now: Optional[datetime] = None) -> str:
    """Open commitments with a due date, as all-day events on the local due
    day, and pending reminders as 15-minute events with an alarm."""
    from agent.reminders import from_utc

    now = now or datetime.utcnow()
    tz_name = _tz(user_id)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Ember//Commitments//EN", "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH", "X-WR-CALNAME:Ember commitments", "REFRESH-INTERVAL;VALUE=DURATION:PT1H",
        "X-PUBLISHED-TTL:PT1H",
    ]
    with SessionLocal() as db:
        loops = db.query(OpenLoop).filter(OpenLoop.user_id == user_id, OpenLoop.status == "open").all()
        for l in loops:
            if l.due_at:
                day = from_utc(l.due_at, tz_name).date()
                lines += [
                    "BEGIN:VEVENT", f"UID:due-{l.id}@ember", f"DTSTAMP:{stamp}",
                    f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}",
                    f"DTEND;VALUE=DATE:{(day + timedelta(days=1)).strftime('%Y%m%d')}",
                    f"SUMMARY:{_ics_text('Due: ' + l.description)}", "TRANSP:TRANSPARENT", "END:VEVENT",
                ]
            if l.remind_at and not l.reminded_at:
                start = l.remind_at
                lines += [
                    "BEGIN:VEVENT", f"UID:remind-{l.id}@ember", f"DTSTAMP:{stamp}",
                    f"DTSTART:{start.strftime('%Y%m%dT%H%M%SZ')}",
                    f"DTEND:{(start + timedelta(minutes=15)).strftime('%Y%m%dT%H%M%SZ')}",
                    f"SUMMARY:{_ics_text('Reminder: ' + l.description)}", "TRANSP:TRANSPARENT",
                    "BEGIN:VALARM", "ACTION:DISPLAY", f"DESCRIPTION:{_ics_text(l.description)}",
                    "TRIGGER:PT0M", "END:VALARM", "END:VEVENT",
                ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(x) for x in lines) + "\r\n"
