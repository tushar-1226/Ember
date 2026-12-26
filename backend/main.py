from ids import new_id
import os
import json
import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, UploadFile, File, Form, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from sse_starlette.sse import EventSourceResponse
from pydantic import BaseModel
from dotenv import load_dotenv
from typing import List, Optional

# Load environment variables FIRST before importing other local modules
load_dotenv()

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg_pool import AsyncConnectionPool

from database import init_db, POSTGRES_URL, SessionLocal, TokenUsage, UserProfile, ChatSession, ChatMessage, UploadedFile, DocumentChunk, Project, User
from sqlalchemy import func, cast, Date
import uuid
import re
from datetime import datetime, timezone
from agent.memory import MemoryStore, get_embedding, FADING_THRESHOLD
from agent.graph import workflow
from agent.extractor import extract_memories_background
from agent.consolidation import consolidate_sensory_to_episodic, decay_low_confidence_memories
from agent import resurfacing
from fastapi.responses import PlainTextResponse, Response
from fastapi import Depends
from agent.auth import get_current_user, verify_token, hash_password, verify_password, needs_rehash, spend_password_check_time, MAX_PASSWORD_CHARS, NO_PASSWORD

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Initialize SQLAlchemy tables
    init_db()

    # The loops below work across every user, so they run as "system" for
    # row-level security (tenancy.py), each in a context of its own.
    from tenancy import system_task
    
    # Start flower background task
    from agent.flower import flower_background_task
    app.state.flower_task = system_task(flower_background_task())

    # Start TTL cleanup background task
    from agent.cleanup import cleanup_background_task
    app.state.cleanup_task = system_task(cleanup_background_task())

    # Pre-generate proactive resurfacing nudges so one's ready before the user asks
    from agent.resurfacing import resurfacing_background_task
    app.state.resurfacing_task = system_task(resurfacing_background_task())

    # Weekly digest: synthesize consolidated patterns across the week
    from agent.reflection import weekly_reflection_background_task
    app.state.reflection_task = system_task(weekly_reflection_background_task())

    # Calendars the user subscribed to by iCal link (agent/calendar_feeds.py)
    from agent.calendar_feeds import calendar_background_task
    app.state.calendar_task = system_task(calendar_background_task())

    # Reminders on commitments and the morning summary (agent/reminders.py)
    from agent.reminders import reminders_background_task
    app.state.reminders_task = system_task(reminders_background_task())

    # Memories the user asked Ember to forget by a date (agent/expiry.py)
    from agent.expiry import expiry_background_task
    app.state.expiry_task = system_task(expiry_background_task())

    # Find out which chat models are answering before anyone picks one.
    from agent.model_health import refresh_if_stale
    refresh_if_stale()

    # Initialize async pool and checkpointer
    app.state.pool = AsyncConnectionPool(conninfo=POSTGRES_URL, max_size=20, kwargs={"autocommit": True}, open=False)
    await app.state.pool.open()
    
    app.state.checkpointer = AsyncPostgresSaver(app.state.pool)
    await app.state.checkpointer.setup()
    
    # Compile the graph with the Postgres checkpointer
    app.state.graph = workflow.compile(checkpointer=app.state.checkpointer)
    # WhatsApp messages arrive by webhook, outside any request that holds the graph.
    from agent import whatsapp
    whatsapp.set_graph(app.state.graph)
    yield
    await app.state.pool.close()

app = FastAPI(title="Memory Agent API", lifespan=lifespan)

# Add CORS middleware for Next.js frontend
_allowed_origins = os.getenv("ALLOWED_ORIGINS", "http://localhost:3000,http://localhost:3001").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in _allowed_origins],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

class RegisterRequest(BaseModel):
    email: str
    password: str

class LoginRequest(BaseModel):
    email: str
    password: str

def _too_many(seconds: int, what: str) -> HTTPException:
    minutes = max(1, round(seconds / 60))
    return HTTPException(
        status_code=429,
        detail=f"Too many {what}. Try again in {minutes} minute{'s' if minutes != 1 else ''}.",
        headers={"Retry-After": str(seconds)},
    )


@app.post("/auth/register", status_code=201)
async def register(req: RegisterRequest, request: Request):
    """Create a new account. Called from the frontend's signup form; the resulting
    id is then used by NextAuth to mint the session's backend JWT."""
    from agent import ratelimit

    ip_key = ratelimit.signup_key(request.client.host if request.client else "unknown")
    is_blocked, wait = ratelimit.blocked(ip_key, ratelimit.SIGNUP_MAX)
    if is_blocked:
        raise _too_many(wait, "sign-ups from this network")
    email = req.email.strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    if len(req.password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters.")
    if len(req.password) > MAX_PASSWORD_CHARS:
        raise HTTPException(status_code=400, detail=f"Password must be at most {MAX_PASSWORD_CHARS} characters.")
    ratelimit.hit(ip_key, ratelimit.SIGNUP_WINDOW)
    with SessionLocal() as db:
        if db.query(User).filter(User.email == email).first():
            raise HTTPException(status_code=409, detail="An account with that email already exists.")
        user = User(id=new_id(), email=email, password_hash=hash_password(req.password))
        db.add(user)
        db.commit()
        return {"id": user.id, "email": user.email}

class PasswordForgotRequest(BaseModel):
    email: str


class PasswordTokenRequest(BaseModel):
    token: str


class PasswordResetRequest(BaseModel):
    token: str
    password: str


@app.post("/auth/password/forgot")
async def password_forgot(req: PasswordForgotRequest, request: Request):
    """Email a reset link, if the address has an account. The answer is the
    same either way, and arrives before the email is even built."""
    from agent.password_reset import request as start_reset
    email = req.email.strip().lower()
    if len(email) > 320 or not EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address.")
    await start_reset(email, request.client.host if request.client else "unknown")
    return {"status": "sent"}


@app.post("/auth/password/check")
async def password_check(req: PasswordTokenRequest):
    """Whether a reset link still works, for the reset page to say so up front."""
    from agent.password_reset import check
    return check(req.token)


@app.post("/auth/password/reset")
async def password_reset(req: PasswordResetRequest):
    from agent.password_reset import notify_changed, reset
    from agent import ratelimit
    if len(req.password) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters.")
    if len(req.password) > MAX_PASSWORD_CHARS:
        raise HTTPException(status_code=400, detail=f"Password must be at most {MAX_PASSWORD_CHARS} characters.")
    email = reset(req.token, req.password)
    if not email:
        raise HTTPException(status_code=400, detail="This link has expired or was already used. Ask for a new one.")
    # A forgotten password often follows a run of wrong guesses.
    ratelimit.clear(ratelimit.login_key(email))
    await notify_changed(email)
    return {"status": "changed"}


@app.post("/auth/login")
async def login(req: LoginRequest):
    """Verify credentials for NextAuth's Credentials provider.

    A missing account and a wrong password get the same answer in the same
    time, so neither the message nor the clock says which emails exist. After
    too many wrong passwords for one email, it is refused for a while (429)."""
    from agent import ratelimit

    email = req.email.strip().lower()
    key = ratelimit.login_key(email)
    is_blocked, wait = ratelimit.blocked(key, ratelimit.LOGIN_MAX_FAILURES)
    if is_blocked:
        raise _too_many(wait, "sign-in attempts for this account")
    password = req.password[:MAX_PASSWORD_CHARS + 1]
    with SessionLocal() as db:
        user = db.query(User).filter(User.email == email).first()
        if not user:
            spend_password_check_time(password)
            ok = False
        else:
            ok = len(req.password) <= MAX_PASSWORD_CHARS and verify_password(password, user.password_hash)
        if not ok:
            ratelimit.hit(key, ratelimit.LOGIN_WINDOW)
            raise HTTPException(status_code=401, detail="Invalid email or password.")
        if needs_rehash(password, user.password_hash):
            user.password_hash = hash_password(password)
            db.commit()
        ratelimit.clear(key)
        return {"id": user.id, "email": user.email}


class OAuthLogin(BaseModel):
    assertion: str  # signed by the Next.js server after Google's OAuth flow


@app.post("/auth/oauth/google")
async def oauth_google(req: OAuthLogin):
    """Find or create the account for a Google sign-in.

    Only the Next.js server can call this usefully: it has just finished
    Google's OAuth flow and vouches for the result with a two-minute token
    signed with AUTH_SECRET (typ "oauth_google"), which never works as a
    session. Google's account id is matched first; failing that a verified
    Google email joins the account that already has it; failing that a new
    account is made, with no password.
    """
    import jwt as pyjwt
    from agent.auth import decode_jwt

    try:
        claims = decode_jwt(req.assertion)
    except pyjwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid sign-in assertion.")
    if claims.get("typ") != "oauth_google" or claims["exp"] - claims.get("iat", 0) > 300:
        raise HTTPException(status_code=401, detail="Invalid sign-in assertion.")
    email = str(claims.get("email") or "").strip().lower()
    if not EMAIL_RE.match(email) or claims.get("email_verified") is not True:
        raise HTTPException(status_code=403, detail="Google didn't confirm this email address.")
    google_sub = str(claims["sub"])

    with SessionLocal() as db:
        user = db.query(User).filter(User.google_sub == google_sub).first()
        created = False
        if not user:
            user = db.query(User).filter(User.email == email).first()
            if user:
                if user.google_sub and user.google_sub != google_sub:
                    raise HTTPException(status_code=409, detail="This email is linked to a different Google account.")
                user.google_sub = google_sub
            else:
                user = User(id=new_id(), email=email, password_hash=NO_PASSWORD, google_sub=google_sub)
                db.add(user)
                created = True
        db.commit()
        return {"id": user.id, "email": user.email, "created": created}

@app.delete("/users/me")
async def delete_account(user_id: str = Depends(get_current_user)):
    """Permanently delete this account and everything it owns. Irreversible."""
    from database import (
        SemanticFact, ProceduralWorkflow, MemoryEmbedding, DocumentChunk,
        Resurfacing, UserConnection, AmbientEvent, FlowerSettings, OpenLoop,
        ApiKey, CliAuthRequest, WeeklyReflection, PrivacySettings, Decision, WellbeingCheckin,
        PasswordReset, ReminderSettings, Notification, PushSubscription, WeeklyReview,
        CalendarFeed, CalendarEvent, CalendarExport, MeetingBrief, ChannelIdentity, ChannelLinkCode,
        Entity, FactEntity, Relation,
    )
    with SessionLocal() as db:
        session_ids = [r[0] for r in db.query(ChatSession.id).filter(ChatSession.user_id == user_id).all()]
        if session_ids:
            db.query(ChatMessage).filter(ChatMessage.session_id.in_(session_ids)).delete(synchronize_session=False)
        db.query(ChatSession).filter(ChatSession.user_id == user_id).delete(synchronize_session=False)
        db.query(Project).filter(Project.user_id == user_id).delete(synchronize_session=False)
        db.query(UploadedFile).filter(UploadedFile.user_id == user_id).delete(synchronize_session=False)
        db.query(DocumentChunk).filter(DocumentChunk.user_id == user_id).delete(synchronize_session=False)
        db.query(MemoryEmbedding).filter(MemoryEmbedding.user_id == user_id).delete(synchronize_session=False)
        db.query(SemanticFact).filter(SemanticFact.user_id == user_id).delete(synchronize_session=False)
        db.query(ProceduralWorkflow).filter(ProceduralWorkflow.user_id == user_id).delete(synchronize_session=False)
        db.query(TokenUsage).filter(TokenUsage.user_id == user_id).delete(synchronize_session=False)
        db.query(Resurfacing).filter(Resurfacing.user_id == user_id).delete(synchronize_session=False)
        db.query(OpenLoop).filter(OpenLoop.user_id == user_id).delete(synchronize_session=False)
        db.query(UserConnection).filter(UserConnection.user_id == user_id).delete(synchronize_session=False)
        db.query(AmbientEvent).filter(AmbientEvent.user_id == user_id).delete(synchronize_session=False)
        db.query(FlowerSettings).filter(FlowerSettings.user_id == user_id).delete(synchronize_session=False)
        db.query(ApiKey).filter(ApiKey.user_id == user_id).delete(synchronize_session=False)
        db.query(CliAuthRequest).filter(CliAuthRequest.user_id == user_id).delete(synchronize_session=False)
        db.query(WeeklyReflection).filter(WeeklyReflection.user_id == user_id).delete(synchronize_session=False)
        db.query(UserProfile).filter(UserProfile.id == user_id).delete(synchronize_session=False)
        db.query(PrivacySettings).filter(PrivacySettings.user_id == user_id).delete(synchronize_session=False)
        db.query(Decision).filter(Decision.user_id == user_id).delete(synchronize_session=False)
        db.query(WellbeingCheckin).filter(WellbeingCheckin.user_id == user_id).delete(synchronize_session=False)
        db.query(ReminderSettings).filter(ReminderSettings.user_id == user_id).delete(synchronize_session=False)
        db.query(Notification).filter(Notification.user_id == user_id).delete(synchronize_session=False)
        db.query(PushSubscription).filter(PushSubscription.user_id == user_id).delete(synchronize_session=False)
        db.query(WeeklyReview).filter(WeeklyReview.user_id == user_id).delete(synchronize_session=False)
        db.query(CalendarEvent).filter(CalendarEvent.user_id == user_id).delete(synchronize_session=False)
        db.query(CalendarFeed).filter(CalendarFeed.user_id == user_id).delete(synchronize_session=False)
        db.query(CalendarExport).filter(CalendarExport.user_id == user_id).delete(synchronize_session=False)
        db.query(MeetingBrief).filter(MeetingBrief.user_id == user_id).delete(synchronize_session=False)
        db.query(ChannelIdentity).filter(ChannelIdentity.user_id == user_id).delete(synchronize_session=False)
        db.query(ChannelLinkCode).filter(ChannelLinkCode.user_id == user_id).delete(synchronize_session=False)
        db.query(Relation).filter(Relation.user_id == user_id).delete(synchronize_session=False)
        db.query(FactEntity).filter(FactEntity.user_id == user_id).delete(synchronize_session=False)
        db.query(Entity).filter(Entity.user_id == user_id).delete(synchronize_session=False)
        db.query(PasswordReset).filter(PasswordReset.user_id == user_id).delete(synchronize_session=False)
        db.query(User).filter(User.id == user_id).delete(synchronize_session=False)
        db.commit()
    return {"status": "success"}


# ---- Headless sign-in: `ember login` from a terminal or editor ----
#
# A terminal can't receive an OAuth redirect and shouldn't be asking for a
# password at a prompt. So the CLI starts a request, the user confirms a short
# code in a browser they're already signed into, and the CLI polls for the key.

class CliStartRequest(BaseModel):
    # Free text the CLI supplies so the approval screen can say *what* is asking
    # ("ember-cli on tushar-laptop"). Advisory only; it's never trusted.
    label: Optional[str] = None

class CliResolveRequest(BaseModel):
    user_code: str
    approve: bool = True

class CliPollRequest(BaseModel):
    device_code: str


@app.post("/auth/cli/start")
async def cli_auth_start(req: CliStartRequest):
    """Begin a device login. Unauthenticated by necessity — the whole point is
    that the caller has no credential yet."""
    from agent.credentials import start_request
    result = start_request(label=req.label)
    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:3000").rstrip("/")
    result["verification_url"] = f"{frontend_url}/cli"
    # Pre-filled so the common path is one click, while the bare URL above still
    # works for anyone who'd rather type the code themselves.
    result["verification_url_complete"] = f"{frontend_url}/cli?code={result['user_code']}"
    return result


@app.get("/auth/cli/request")
async def cli_auth_describe(code: str, user_id: str = Depends(get_current_user)):
    """What the browser shows before the user confirms. Requires a signed-in
    user so a random visitor can't enumerate pending codes."""
    from agent.credentials import describe_request
    described = describe_request(code)
    if described is None:
        raise HTTPException(status_code=404, detail="That code has expired or doesn't exist.")
    return described


@app.post("/auth/cli/resolve")
async def cli_auth_resolve(req: CliResolveRequest, user_id: str = Depends(get_current_user)):
    """Approve or deny a pending login, as the signed-in user. The key is issued
    to whoever confirms here — which is why this is the only authenticated step."""
    from agent.credentials import resolve_request
    status = resolve_request(req.user_code, user_id, req.approve)
    if status == "unknown":
        raise HTTPException(status_code=404, detail="That code has expired or doesn't exist.")
    return {"status": status}


@app.post("/auth/cli/poll")
async def cli_auth_poll(req: CliPollRequest):
    """The CLI's side of the flow. Returns the key exactly once, on the first
    poll after approval; the device code is the only thing proving it's the
    same client that started the request."""
    from agent.credentials import poll_request
    return poll_request(req.device_code)


@app.get("/auth/keys")
async def list_api_keys(user_id: str = Depends(get_current_user)):
    """Every machine currently signed in. The keys themselves can't be shown
    again — only enough of each to tell them apart."""
    from agent.credentials import list_keys
    return list_keys(user_id)


class McpKeyRequest(BaseModel):
    label: str
    read_only: bool = False

MAX_MCP_KEYS = 20


@app.post("/auth/keys/mcp", status_code=201)
async def create_mcp_key(req: McpKeyRequest, user_id: str = Depends(get_current_user)):
    """A key for an AI tool to reach the memory over MCP (agent/mcp_server.py).
    It works on /mcp only. Shown this once; only its hash is kept."""
    from agent import ratelimit
    from agent.credentials import MCP_SCOPES, count_keys, issue_key
    label = " ".join((req.label or "").split())[:60]
    if not label:
        raise HTTPException(status_code=400, detail="Give the connection a name, like the app it's for.")
    if count_keys(user_id, MCP_SCOPES) >= MAX_MCP_KEYS:
        raise HTTPException(status_code=400, detail=f"You have {MAX_MCP_KEYS} connections already. Remove one first.")
    if ratelimit.hit(f"mcp:new-key:{user_id}", 3600) > 20:
        raise _too_many(3600, "new connections")
    scope = "mcp_read" if req.read_only else "mcp"
    key = issue_key(user_id, label=label, scope=scope)
    public_api = os.getenv("PUBLIC_API_URL", "http://localhost:8080").rstrip("/")
    return {"key": key, "label": label, "scope": scope, "url": f"{public_api}/mcp"}


# ---- Ember as an MCP server: the memory, for the user's other AI tools ----

@app.post("/mcp")
async def mcp_endpoint(request: Request):
    from agent.mcp_server import handle_http
    return await handle_http(request)


@app.api_route("/mcp", methods=["GET", "DELETE"])
async def mcp_no_stream():
    """Stateless server: no server-to-client stream and no session to end."""
    return Response(status_code=405, headers={"Allow": "POST"})


@app.delete("/auth/keys/{key_id}")
async def revoke_api_key(key_id: str, user_id: str = Depends(get_current_user)):
    """Sign one machine out. Takes effect on its next request."""
    from agent.credentials import revoke_key
    if not revoke_key(user_id, key_id):
        raise HTTPException(status_code=404, detail="Not found.")
    return {"status": "revoked"}


class ChatRequest(BaseModel):
    message: str
    thread_id: str = "default_thread"
    model_key: str = "nemotron"
    temporary: bool = False  # temporary chats aren't persisted or mined for memory
    project_id: Optional[str] = None
    enable_web_search: bool = True
    # Answer as Ember stood on this date (YYYY-MM-DD or ISO) instead of today.
    as_of: Optional[str] = None
    # Asking the same message again (after /chat/regenerate): don't take its
    # memories a second time.
    regenerate: bool = False

@app.get("/models")
async def list_models():
    """The models Ember can use, with each one's special ability. Source of truth
    for the frontend dropdown so it never drifts out of sync with the backend."""
    from agent.models import list_models as _list
    from agent.model_health import refresh_if_stale
    refresh_if_stale()  # in the background; this response uses what's known now
    return _list()

def _assert_owns_thread(db, thread_id: str, user_id: str) -> None:
    """A ChatSession row may not exist yet for a brand-new thread; only block
    access when a session for this thread_id exists and belongs to someone else."""
    session = db.query(ChatSession).filter(ChatSession.id == thread_id).first()
    if session and session.user_id != user_id:
        raise HTTPException(status_code=404, detail="Not found.")

# ---- Ember Code: browse a session's sandboxed workspace ----
@app.get("/code/files")
async def code_files(thread_id: str, user_id: str = Depends(get_current_user)):
    """List the files/dirs in a coding session's workspace."""
    from agent.coding_tools import list_tree
    with SessionLocal() as db:
        _assert_owns_thread(db, thread_id, user_id)
    return list_tree(thread_id)

@app.get("/code/file")
async def code_file(thread_id: str, path: str, user_id: str = Depends(get_current_user)):
    """Read one file from a coding session's workspace."""
    from agent.coding_tools import read_workspace_file
    with SessionLocal() as db:
        _assert_owns_thread(db, thread_id, user_id)
    return {"path": path, "content": read_workspace_file(thread_id, path)}

@app.get("/memory/episodic")
async def get_episodic_memories(request: Request, user_id: str = Depends(get_current_user)):
    """
    Returns actual episodic memories derived from LangGraph checkpoints, limited
    to threads owned by this user.
    """
    memories = []
    try:
        with SessionLocal() as db:
            owned_threads = {
                row[0] for row in db.query(ChatSession.id).filter(ChatSession.user_id == user_id).all()
            }
        async with request.app.state.pool.connection() as conn:
            async with conn.cursor() as cur:
                await cur.execute("SELECT thread_id, MAX(checkpoint->>'ts') as last_updated FROM checkpoints GROUP BY thread_id ORDER BY last_updated DESC;")
                rows = await cur.fetchall()
                for row in rows:
                    thread_id = row[0]
                    if thread_id not in owned_threads:
                        continue
                    last_updated = row[1]
                    memories.append({
                        "id": thread_id,
                        "timestamp": last_updated,
                        "confidence": 1.0,
                        "summary": f"Conversation Thread: {thread_id}",
                        "participants": ["User", "Agent"],
                        "relevanceScore": 1.0,
                        "sourceConversationId": thread_id,
                        "tags": ["conversation"]
                    })
    except Exception as e:
        print(f"Error fetching episodic memories: {e}")
        
    return memories

@app.get("/memory/semantic")
async def get_semantic_memories(user_id: str = Depends(get_current_user)):
    return MemoryStore.get_semantic(user_id)

@app.get("/memory/procedural")
async def get_procedural_memories(user_id: str = Depends(get_current_user)):
    return MemoryStore.get_procedural(user_id)

@app.get("/tokens/stats")
async def get_token_stats(user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        stats = db.query(
            TokenUsage.model_key,
            func.sum(TokenUsage.tokens_in).label('total_in'),
            func.sum(TokenUsage.tokens_out).label('total_out')
        ).filter(TokenUsage.user_id == user_id).group_by(TokenUsage.model_key).all()
        return [{"model": s[0], "tokens_in": s[1] or 0, "tokens_out": s[2] or 0} for s in stats]

@app.get("/dashboard/profile")
async def get_user_profile(user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        profile = db.query(UserProfile).filter(UserProfile.id == user_id).first()
        if profile:
            return {
                "preferred_language": profile.preferred_language,
                "asking_tone": profile.asking_tone,
                "user_style": profile.user_style,
                "last_updated": profile.last_updated.isoformat() if profile.last_updated else None
            }
        return {"preferred_language": "Unknown", "asking_tone": "Unknown", "user_style": "Unknown"}

@app.get("/chats")
async def get_chats(project_id: Optional[str] = None, user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        query = db.query(ChatSession).filter(ChatSession.user_id == user_id)
        if project_id:
            query = query.filter(ChatSession.project_id == project_id)
        else:
            query = query.filter(ChatSession.project_id.is_(None))
        chats = query.order_by(ChatSession.updated_at.desc()).all()
        return [{"id": c.id, "title": c.title, "updated_at": c.updated_at.isoformat()} for c in chats]

@app.get("/chats/{session_id}")
async def get_chat_history(session_id: str, user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        _assert_owns_thread(db, session_id, user_id)
        messages = db.query(ChatMessage).filter(ChatMessage.session_id == session_id).order_by(ChatMessage.timestamp.asc()).all()
        return [
            {
                "id": m.id, "role": m.role, "content": m.content, "timestamp": m.timestamp.isoformat(),
                "used_memories": m.used_memory_ids, "status": m.status,
            }
            for m in messages
        ]

@app.delete("/chats/{session_id}")
async def delete_chat(session_id: str, user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        # Optional: Verify ownership first
        db.query(ChatMessage).filter(ChatMessage.session_id == session_id).delete()
        db.query(ChatSession).filter(ChatSession.id == session_id, ChatSession.user_id == user_id).delete()
        db.commit()
    return {"status": "success"}

# ---- Projects ----
class ProjectCreateRequest(BaseModel):
    title: str
    description: str = ""

class ProjectUpdateRequest(BaseModel):
    title: str = None
    description: str = None
    instructions: str = None

@app.get("/projects")
async def get_projects(user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        projects = db.query(Project).filter(Project.user_id == user_id).order_by(Project.updated_at.desc()).all()
        return [
            {
                "id": p.id,
                "title": p.title,
                "description": p.description,
                "instructions": p.instructions,
                "updated_at": p.updated_at.isoformat() if p.updated_at else p.created_at.isoformat()
            }
            for p in projects
        ]

@app.post("/projects")
async def create_project(req: ProjectCreateRequest, user_id: str = Depends(get_current_user)):
    project_id = new_id()
    with SessionLocal() as db:
        new_proj = Project(
            id=project_id,
            user_id=user_id,
            title=req.title,
            description=req.description,
            instructions=""
        )
        db.add(new_proj)
        db.commit()
        return {"id": project_id, "title": new_proj.title, "description": new_proj.description}

@app.get("/projects/{project_id}")
async def get_project(project_id: str, user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        p = db.query(Project).filter(Project.id == project_id, Project.user_id == user_id).first()
        if not p:
            raise HTTPException(status_code=404, detail="Project not found.")
        return {
            "id": p.id,
            "title": p.title,
            "description": p.description,
            "instructions": p.instructions,
            "updated_at": p.updated_at.isoformat() if p.updated_at else p.created_at.isoformat()
        }

@app.put("/projects/{project_id}")
async def update_project(project_id: str, req: ProjectUpdateRequest, user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        p = db.query(Project).filter(Project.id == project_id, Project.user_id == user_id).first()
        if not p:
            raise HTTPException(status_code=404, detail="Project not found.")
        
        if req.title is not None:
            p.title = req.title
        if req.description is not None:
            p.description = req.description
        if req.instructions is not None:
            p.instructions = req.instructions
            
        db.commit()
        return {"status": "success"}

@app.delete("/projects/{project_id}")
async def delete_project(project_id: str, user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        chats = db.query(ChatSession).filter(ChatSession.project_id == project_id, ChatSession.user_id == user_id).all()
        chat_ids = [c.id for c in chats]
        if chat_ids:
            db.query(ChatMessage).filter(ChatMessage.session_id.in_(chat_ids)).delete(synchronize_session=False)
            db.query(ChatSession).filter(ChatSession.project_id == project_id, ChatSession.user_id == user_id).delete(synchronize_session=False)
        db.query(Project).filter(Project.id == project_id, Project.user_id == user_id).delete(synchronize_session=False)
        db.commit()
    return {"status": "success"}

class CorrectionRequest(BaseModel):
    correction: str

@app.post("/memory/{memory_id}/correct")
async def correct_memory(memory_id: str, payload: CorrectionRequest, user_id: str = Depends(get_current_user)):
    # Correcting a semantic fact creates a new version, so the memory's id
    # changes — hand it back rather than leaving the caller pointing at the
    # superseded row.
    corrected_id = MemoryStore.correct_memory(memory_id, payload.correction, user_id)
    if not corrected_id:
        raise HTTPException(
            status_code=404, detail="Memory not found, or no longer the current version."
        )
    return {"status": "success", "id": corrected_id}

# ---- Regenerate & Edit ----
# Both rewind the conversation to just before one of the user's messages; the
# client then sends that message (or its edit) again through /chat/stream.
# The saved messages and the graph's own state are rewound together, matched
# by position among the user's messages counted from the end, because the
# graph's copy of a message can differ in text (document context is added).

async def _rewind_graph(graph, thread_id: str, user_turns_from_end: int) -> None:
    """Drop the graph's messages from the Nth-from-last human message on."""
    from langchain_core.messages import RemoveMessage
    config = {"configurable": {"thread_id": thread_id}}
    state = await graph.aget_state(config)
    msgs = (state.values or {}).get("messages", []) if state else []
    humans = [i for i, m in enumerate(msgs) if m.type == "human"]
    if user_turns_from_end < 1 or user_turns_from_end > len(humans):
        return
    cut = humans[-user_turns_from_end]
    await graph.aupdate_state(config, {"messages": [RemoveMessage(id=m.id) for m in msgs[cut:]]})


def _rewind_saved(db, thread_id: str, user_index: int):
    """Delete the saved messages from the user's message number user_index
    (0-based, among user messages) on. Returns (that message, how many user
    messages it was from the end)."""
    msgs = (
        db.query(ChatMessage)
        .filter(ChatMessage.session_id == thread_id)
        .order_by(ChatMessage.timestamp.asc())
        .all()
    )
    user_positions = [i for i, m in enumerate(msgs) if m.role == "user"]
    if not 0 <= user_index < len(user_positions):
        raise HTTPException(status_code=400, detail="That message isn't in this chat.")
    cut = user_positions[user_index]
    target = msgs[cut]
    for m in msgs[cut:]:
        db.delete(m)
    db.commit()
    return target, len(user_positions) - user_index


class RegenerateRequest(BaseModel):
    thread_id: str


@app.post("/chat/regenerate")
async def regenerate_chat(req: RegenerateRequest, request: Request, user_id: str = Depends(get_current_user)):
    """Rewind to before the last user message and return it to be asked again.
    Works whether that message got a reply, a stopped reply, or none."""
    from agent.turn import wait_until_settled
    await wait_until_settled(req.thread_id)  # a just-stopped reply is still saving
    with SessionLocal() as db:
        _assert_owns_thread(db, req.thread_id, user_id)
        n_users = (
            db.query(ChatMessage)
            .filter(ChatMessage.session_id == req.thread_id, ChatMessage.role == "user")
            .count()
        )
        if n_users == 0:
            raise HTTPException(status_code=400, detail="Nothing to regenerate yet.")
        target, from_end = _rewind_saved(db, req.thread_id, n_users - 1)
        message = target.content
    await _rewind_graph(request.app.state.graph, req.thread_id, from_end)
    return {"message": message}


class EditMessageRequest(BaseModel):
    thread_id: str
    # Which of the user's messages, 0-based, in order. The client knows the
    # position but not the id of a message it sent in this session.
    user_index: int


@app.post("/chat/edit")
async def edit_message(req: EditMessageRequest, request: Request, user_id: str = Depends(get_current_user)):
    """Rewind to before one of the user's messages, so its edit can be sent."""
    from agent.turn import wait_until_settled
    await wait_until_settled(req.thread_id)
    with SessionLocal() as db:
        _assert_owns_thread(db, req.thread_id, user_id)
        _, from_end = _rewind_saved(db, req.thread_id, req.user_index)
    await _rewind_graph(request.app.state.graph, req.thread_id, from_end)
    return {"status": "success"}

# ---- Suggestions & Execution Sandbox ----
@app.get("/chats/{thread_id}/suggestions")
async def get_chat_suggestions(thread_id: str, user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        _assert_owns_thread(db, thread_id, user_id)
        messages = db.query(ChatMessage).filter(ChatMessage.session_id == thread_id).order_by(ChatMessage.timestamp).all()
        if not messages:
            return {"suggestions": []}
            
    recent = messages[-5:]
    history = "\n".join([f"{m.role}: {m.content[:500]}" for m in recent])
    
    prompt = f"Based on this chat history, suggest 3 short, insightful follow-up questions the user could ask. Never use emojis. Return ONLY a valid JSON array of 3 strings. Example: [\"Question 1?\", \"Question 2?\", \"Question 3?\"]\n\nHistory:\n{history}"
    
    try:
        from agent.models import background_llm
        import json
        import re
        llm = background_llm(temperature=0.3)
        resp = llm.invoke(prompt)
        match = re.search(r'\[.*\]', resp.content, re.DOTALL)
        if match:
            sugs = json.loads(match.group(0))
            return {"suggestions": sugs[:3]}
        return {"suggestions": []}
    except Exception as e:
        print(f"Suggestions error: {e}")
        return {"suggestions": []}

# ---- File Upload with Chunking + Embedding ----
def _chunk_text(text: str, chunk_size: int = 500, overlap: int = 50) -> list:
    """Split text into overlapping chunks by word count."""
    words = text.split()
    chunks = []
    start = 0
    while start < len(words):
        end = start + chunk_size
        chunk = " ".join(words[start:end])
        if chunk.strip():
            chunks.append(chunk)
        start += chunk_size - overlap
    return chunks

@app.post("/upload")
async def upload_file(file: UploadFile = File(...), session_id: str = Form("default"), user_id: str = Depends(get_current_user)):
    """Upload a file for analysis. Supports PDF, CSV, TXT, and code files. Chunks and embeds for RAG."""
    content = await file.read()
    filename = file.filename or "unknown"
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else 'txt'
    
    extracted = ""
    if ext == 'pdf':
        try:
            from PyPDF2 import PdfReader
            import io
            reader = PdfReader(io.BytesIO(content))
            extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as e:
            extracted = f"Error reading PDF: {e}"
    elif ext == 'csv':
        try:
            import pandas as pd
            import io
            df = pd.read_csv(io.BytesIO(content))
            extracted = f"CSV with {len(df)} rows and {len(df.columns)} columns.\nColumns: {', '.join(df.columns)}\n\nFirst 20 rows:\n{df.head(20).to_string()}"
        except Exception as e:
            extracted = f"Error reading CSV: {e}"
    elif ext in ('xlsx', 'xls'):
        try:
            import pandas as pd
            import io
            engine = 'openpyxl' if ext == 'xlsx' else None
            sheets = pd.read_excel(io.BytesIO(content), sheet_name=None, engine=engine)
            parts = []
            for name, df in sheets.items():
                parts.append(
                    f"Sheet '{name}' — {len(df)} rows × {len(df.columns)} columns.\n"
                    f"Columns: {', '.join(str(c) for c in df.columns)}\n\n"
                    f"First 20 rows:\n{df.head(20).to_string()}"
                )
            extracted = "\n\n".join(parts) if parts else "Empty spreadsheet."
        except Exception as e:
            extracted = f"Error reading Excel file: {e}"
    elif ext in ('png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp'):
        # Images have no extractable text; record a placeholder so the file is
        # tracked and shown as an attachment. (Vision OCR could slot in here.)
        extracted = f"[Image file: {filename} — {len(content)} bytes. No text extracted.]"
    else:
        try:
            extracted = content.decode('utf-8', errors='replace')
        except:
            extracted = "Binary file - could not extract text."
    
    file_id = new_id()
    with SessionLocal() as db:
        _assert_owns_thread(db, session_id, user_id)
        upload = UploadedFile(
            id=file_id,
            user_id=user_id,
            session_id=session_id,
            filename=filename,
            file_type=ext,
            extracted_text=extracted
        )
        db.add(upload)
        db.commit()

    # Chunk and embed in background
    async def _chunk_and_embed():
        try:
            chunks = _chunk_text(extracted)
            for i, chunk_text in enumerate(chunks):
                emb = get_embedding(chunk_text)
                if emb:
                    with SessionLocal() as db:
                        dc = DocumentChunk(
                            id=new_id(),
                            user_id=user_id,
                            file_id=file_id,
                            session_id=session_id,
                            chunk_index=i,
                            text=chunk_text,
                            embedding=emb,
                        )
                        db.add(dc)
                        db.commit()
            print(f"✅ Embedded {len(chunks)} chunks for {filename}")
        except Exception as e:
            print(f"⚠️  Chunk embedding failed for {filename}: {e}")
    asyncio.create_task(_chunk_and_embed())

    return {"id": file_id, "filename": filename, "type": ext, "chars": len(extracted)}

@app.get("/uploads/{session_id}")
async def get_uploads(session_id: str, user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        _assert_owns_thread(db, session_id, user_id)
        files = db.query(UploadedFile).filter(UploadedFile.session_id == session_id).all()
        return [{"id": f.id, "filename": f.filename, "type": f.file_type, "chars": len(f.extracted_text or "")} for f in files]

# ---- Enhanced Analytics ----
@app.get("/tokens/timeseries")
async def get_token_timeseries(user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        rows = db.query(
            cast(TokenUsage.timestamp, Date).label('date'),
            TokenUsage.model_key,
            func.sum(TokenUsage.tokens_in).label('total_in'),
            func.sum(TokenUsage.tokens_out).label('total_out')
        ).filter(TokenUsage.user_id == user_id).group_by('date', TokenUsage.model_key).order_by('date').all()
        return [{"date": str(r[0]), "model": r[1], "tokens_in": r[2] or 0, "tokens_out": r[3] or 0} for r in rows]

@app.get("/dashboard/analytics")
async def get_dashboard_analytics(user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        owned_session_ids = db.query(ChatSession.id).filter(ChatSession.user_id == user_id).subquery()

        # Chat frequency (last 30 days)
        chat_freq = db.query(
            cast(ChatMessage.timestamp, Date).label('date'),
            func.count(ChatMessage.id).label('count')
        ).filter(
            ChatMessage.role == 'user', ChatMessage.session_id.in_(owned_session_ids)
        ).group_by('date').order_by('date').all()

        # Model usage distribution
        model_dist = db.query(
            TokenUsage.model_key,
            func.count(TokenUsage.id).label('count')
        ).filter(TokenUsage.user_id == user_id).group_by(TokenUsage.model_key).all()

        # Total stats
        total_chats = db.query(func.count(ChatSession.id)).filter(ChatSession.user_id == user_id).scalar() or 0
        total_messages = db.query(func.count(ChatMessage.id)).filter(ChatMessage.session_id.in_(owned_session_ids)).scalar() or 0

        return {
            "chat_frequency": [{"date": str(r[0]), "count": r[1]} for r in chat_freq],
            "model_distribution": [{"model": r[0], "count": r[1]} for r in model_dist],
            "total_chats": total_chats,
            "total_messages": total_messages
        }

def _to_sse(event: dict) -> dict:
    """Canonical turn event -> the legacy SSE shape the web UI already parses."""
    kind = event["type"]
    if kind == "text":
        return {"text": event["text"]}
    if kind == "tool_start":
        return {"tool_start": event["name"], "tool_input": event.get("input")}
    if kind == "tool_end":
        return {"tool_end": event["name"]}
    if kind == "memory_used":
        return {"memory_used": event["memories"]}
    if kind == "model_fallback":
        return {"model_fallback": {k: v for k, v in event.items() if k != "type"}}
    if kind == "error":
        return {"error": event["message"]}
    if kind == "done":
        out = {"done": True}
        if "tokens_in" in event:
            out["tokens_in"] = event["tokens_in"]
            out["tokens_out"] = event["tokens_out"]
        return out
    return event


@app.post("/chat/stream")
async def chat_stream(request: Request, body: ChatRequest, user_id: str = Depends(get_current_user)):
    """The web UI's turn: server-side tools, sandboxed to this session's workspace."""
    from agent.turn import run_turn

    async def event_generator():
        async for event in run_turn(
            request.app.state.graph,
            user_id=user_id,
            message=body.message,
            thread_id=body.thread_id,
            model_key=body.model_key,
            temporary=body.temporary,
            project_id=body.project_id,
            enable_web_search=body.enable_web_search,
            as_of=_parse_as_of(body.as_of) if body.as_of else None,
            tool_host="server",
            is_disconnected=request.is_disconnected,
            regenerate=body.regenerate,
        ):
            yield {"data": json.dumps(_to_sse(event))}

    return EventSourceResponse(event_generator())

# ---- Ember Code over WebSocket: tools execute on the client ----

AUTH_FRAME_TIMEOUT = 15.0


@app.get("/agent/tools")
async def agent_tool_manifest():
    """The client-executed tool contract. A CLI or extension can check against
    this that it implements every tool the server will ask it to run."""
    from agent import client_tools
    return {
        "protocol": client_tools.PROTOCOL_VERSION,
        "tools": client_tools.tool_manifest(),
    }


@app.websocket("/agent/ws")
async def agent_ws(websocket: WebSocket):
    """A terminal or editor session. Same graph, same memory, same persistence
    as /chat/stream — but the filesystem and shell tools run on the client, in
    the user's real project, instead of in a server-side sandbox."""
    from agent import client_tools
    from agent.ws_session import AgentSession

    await websocket.accept()

    # Authenticate with a frame rather than a header: browsers can't set headers
    # on a WebSocket handshake, and a token in the query string ends up in logs.
    try:
        frame = await asyncio.wait_for(websocket.receive_json(), timeout=AUTH_FRAME_TIMEOUT)
    except (asyncio.TimeoutError, WebSocketDisconnect, ValueError):
        await websocket.close(code=4401, reason="Expected an auth frame.")
        return

    if frame.get("type") != "auth" or not frame.get("token"):
        await websocket.close(code=4401, reason="Expected an auth frame.")
        return

    client_protocol = frame.get("protocol")
    if client_protocol is not None and client_protocol != client_tools.PROTOCOL_VERSION:
        # Fail loudly at the handshake instead of later, in the middle of a turn,
        # where a contract mismatch looks like a model problem.
        await websocket.close(
            code=4426,
            reason=f"Protocol {client_protocol} unsupported; server speaks {client_tools.PROTOCOL_VERSION}.",
        )
        return

    try:
        user_id = verify_token(frame["token"])
    except HTTPException:
        await websocket.close(code=4401, reason="Authentication failed.")
        return
    import tenancy
    tenancy.set_user(user_id)

    await AgentSession(websocket, user_id, websocket.app.state.graph).serve()


# ---- Memory Search & Stats ----
@app.get("/memory/search")
async def search_memories(q: str, top_k: int = 5, user_id: str = Depends(get_current_user)):
    """Semantic search across this user's stored memories."""
    results = MemoryStore.search_memories(q, user_id=user_id, top_k=top_k)
    return results

@app.get("/memory/lab")
async def memory_lab(q: str, top_k: int = 5, user_id: str = Depends(get_current_user)):
    """Compare naive similarity-only retrieval against a confidence+recency
    weighted re-ranking, so retrieval quality is something you can actually
    look at instead of just claim."""
    naive = MemoryStore.search_memories(q, user_id=user_id, top_k=top_k)
    weighted = MemoryStore.search_memories_weighted(q, user_id=user_id, top_k=top_k)
    return {
        "naive": [{"content": m["content"], "score": m["similarity"], "confidence": m["confidence"]} for m in naive],
        "weighted": [{"content": m["content"], "score": m["score"], "confidence": m["confidence"]} for m in weighted],
    }

@app.get("/memory/stats")
async def get_memory_stats(user_id: str = Depends(get_current_user)):
    """Get memory statistics for the dashboard, scoped to this user."""
    from database import SemanticFact, ProceduralWorkflow, active_facts_clause
    with SessionLocal() as db:
        # Superseded facts are history, not beliefs — counting them would tell
        # the user Ember knows more about them than it acts on.
        active = (SemanticFact.user_id == user_id, active_facts_clause())
        semantic_count = db.query(func.count(SemanticFact.id)).filter(*active).scalar() or 0
        procedural_count = db.query(func.count(ProceduralWorkflow.id)).filter(ProceduralWorkflow.user_id == user_id).scalar() or 0

        oldest = db.query(func.min(SemanticFact.timestamp)).filter(*active).scalar()
        newest = db.query(func.max(SemanticFact.timestamp)).filter(*active).scalar()
        avg_conf = db.query(func.avg(SemanticFact.confidence)).filter(*active).scalar()
        revised_count = (
            db.query(func.count(SemanticFact.id))
            .filter(SemanticFact.user_id == user_id, SemanticFact.status == "superseded")
            .scalar()
            or 0
        )

        return {
            "semantic_count": semantic_count,
            "procedural_count": procedural_count,
            "revised_count": revised_count,
            "oldest_memory": oldest.isoformat() if oldest else None,
            "newest_memory": newest.isoformat() if newest else None,
            "avg_confidence": round(avg_conf, 3) if avg_conf else None
        }

@app.get("/memory/graph")
async def get_memory_graph(user_id: str = Depends(get_current_user)):
    """Returns semantic facts formatted for a force-directed graph visualization."""
    from database import SemanticFact, active_facts_clause
    with SessionLocal() as db:
        facts = (
            db.query(SemanticFact)
            .filter(SemanticFact.user_id == user_id, active_facts_clause())
            .all()
        )

        nodes = []
        links = []
        categories = set()
        
        for fact in facts:
            nodes.append({
                "id": fact.id,
                "label": fact.fact,
                "category": fact.category,
                "val": fact.strength or 1.0,
                "group": "fact"
            })
            if fact.category:
                categories.add(fact.category)
                links.append({
                    "source": fact.id,
                    "target": f"cat_{fact.category}",
                    "value": fact.confidence or 1.0
                })
                
        for cat in categories:
            nodes.append({
                "id": f"cat_{cat}",
                "label": cat,
                "category": "category",
                "val": 2.0,
                "group": "category"
            })
            
        return {"nodes": nodes, "links": links}

@app.get("/memory/facts")
async def list_semantic_facts(
    skip: int = 0,
    limit: int = 100,
    session_id: Optional[str] = None,
    include_superseded: bool = False,
    user_id: str = Depends(get_current_user),
):
    """List semantic facts for the dashboard. Pass `session_id` to scope to
    facts noticed during one specific conversation (used by the "what Ember
    is noticing" strip).

    Superseded facts are excluded by default — this endpoint answers "what does
    Ember believe about me", and a corrected belief is no longer an answer to
    that. Pass `include_superseded=true` to see the full record."""
    from database import SemanticFact, active_facts_clause
    with SessionLocal() as db:
        query = db.query(SemanticFact).filter(SemanticFact.user_id == user_id)
        if not include_superseded:
            query = query.filter(active_facts_clause())
        if session_id:
            query = query.filter(SemanticFact.session_id == session_id)
        facts = query.order_by(SemanticFact.timestamp.desc()).offset(skip).limit(limit).all()
        return [
            {
                "id": f.id,
                "fact": f.fact,
                "category": f.category,
                "entity": f.entity,
                "confidence": f.confidence,
                "strength": f.strength,
                "last_accessed": f.last_accessed.isoformat() if f.last_accessed else None,
                "timestamp": f.timestamp.isoformat() if f.timestamp else None,
                "pinned": bool(f.pinned),
                "expires_at": f.expires_at.isoformat() if f.expires_at else None,
                "expiry_source": f.expiry_source,
                "no_resurface": bool(f.no_resurface),
            }
            for f in facts
        ]

@app.delete("/memory/clear")
async def clear_all_memory(user_id: str = Depends(get_current_user)):
    """Permanently forget every stored memory for this user. Irreversible."""
    from database import SemanticFact, ProceduralWorkflow, MemoryEmbedding
    with SessionLocal() as db:
        db.query(MemoryEmbedding).filter(MemoryEmbedding.user_id == user_id).delete(synchronize_session=False)
        db.query(SemanticFact).filter(SemanticFact.user_id == user_id).delete(synchronize_session=False)
        db.query(ProceduralWorkflow).filter(ProceduralWorkflow.user_id == user_id).delete(synchronize_session=False)
        db.commit()
    return {"status": "success"}

@app.delete("/memory/facts/{fact_id}")
async def delete_semantic_fact(fact_id: str, user_id: str = Depends(get_current_user)):
    """Delete a semantic memory explicitly (only if it belongs to this user),
    with its embedding and anything summarised from it (agent/expiry.py)."""
    from agent.expiry import forget_facts
    with SessionLocal() as db:
        if not forget_facts(db, user_id, [fact_id]):
            raise HTTPException(status_code=404, detail="Memory not found.")
        db.commit()
    return {"status": "success"}


class ExpiryRequest(BaseModel):
    # An ISO date or timestamp, or a span like "30 days"; null clears it.
    expires_at: Optional[str] = None


@app.put("/memory/facts/{fact_id}/expiry")
async def set_fact_expiry(fact_id: str, payload: ExpiryRequest, user_id: str = Depends(get_current_user)):
    """Forget this memory on a date, or clear its date. Only current memories."""
    from agent.expiry import check_future, parse_expiry, set_expiry
    when = None
    if payload.expires_at:
        when = parse_expiry(payload.expires_at[:60])
        if when is None:
            raise HTTPException(status_code=400, detail="expires_at must be a date, like 2027-03-31.")
        problem = check_future(when)
        if problem:
            raise HTTPException(status_code=400, detail=problem)
    result = set_expiry(user_id, fact_id, when, "user")
    if not result:
        raise HTTPException(status_code=404, detail="Memory not found.")
    return result


class ResurfaceRequest(BaseModel):
    no_resurface: bool


@app.put("/memory/facts/{fact_id}/resurface")
async def set_fact_resurface(fact_id: str, payload: ResurfaceRequest, user_id: str = Depends(get_current_user)):
    """Whether Ember may bring this memory up on its own."""
    from agent.expiry import set_no_resurface
    result = set_no_resurface(user_id, fact_id, payload.no_resurface)
    if not result:
        raise HTTPException(status_code=404, detail="Memory not found.")
    return result


@app.get("/memory/expiring")
async def list_expiring(days: int = 30, user_id: str = Depends(get_current_user)):
    """Current memories Ember will forget within `days`, soonest first."""
    from agent.expiry import expiring
    return expiring(user_id, max(1, min(days, 3650)))

class PinRequest(BaseModel):
    pinned: bool

@app.post("/memory/facts/{fact_id}/pin")
async def pin_semantic_fact(fact_id: str, payload: PinRequest, user_id: str = Depends(get_current_user)):
    """Pin/unpin a memory. Pinned memories are skipped by the decay sweep."""
    from database import SemanticFact
    with SessionLocal() as db:
        fact = db.query(SemanticFact).filter(SemanticFact.id == fact_id, SemanticFact.user_id == user_id).first()
        if not fact:
            raise HTTPException(status_code=404, detail="Memory not found.")
        fact.pinned = payload.pinned
        db.commit()
    # Pinning means keep: a category retention rule stops applying, and
    # resumes on unpin.
    from agent.expiry import refresh_policy
    refresh_policy(user_id, [fact_id])
    return {"status": "success", "pinned": payload.pinned}

# ---- Time travel: what Ember believed on a past date ----

def _parse_as_of(value: str) -> datetime:
    """Accept a plain date (YYYY-MM-DD) or a full ISO timestamp."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail="date must be YYYY-MM-DD or an ISO timestamp.")
    if parsed.tzinfo is not None:
        parsed = parsed.replace(tzinfo=None)
    # A bare date means "as things stood at the end of that day".
    if len(value.strip()) == 10:
        parsed = parsed.replace(hour=23, minute=59, second=59)
    return parsed


@app.get("/memory/as-of")
async def memory_as_of(date: str, user_id: str = Depends(get_current_user)):
    """What Ember believed about this user on a given date.

    Only possible because revisions supersede instead of overwriting — each fact
    records when it was learned and when it stopped being true, so the belief set
    can be replayed. `changed_since` counts beliefs that have been revised
    between then and now: the interesting number.
    """
    from database import SemanticFact, active_as_of_clause, active_facts_clause

    as_of = _parse_as_of(date)
    now = datetime.utcnow()
    # A bare date resolves to the end of that day, so "today" lands in the
    # future by a few hours — clamp rather than refuse. Only a genuinely future
    # day is an error.
    if as_of.date() > now.date():
        raise HTTPException(status_code=400, detail="date must be today or in the past.")
    as_of = min(as_of, now)

    with SessionLocal() as db:
        believed = (
            db.query(SemanticFact)
            .filter(SemanticFact.user_id == user_id, active_as_of_clause(as_of))
            .order_by(SemanticFact.created_at.asc())
            .all()
        )
        current_ids = {
            f.id
            for f in db.query(SemanticFact.id)
            .filter(SemanticFact.user_id == user_id, active_facts_clause())
            .all()
        }
        current_count = len(current_ids)

    facts = [
        {
            "id": f.id,
            "fact": f.fact,
            "category": f.category,
            "entity": f.entity,
            "confidence": f.confidence,
            "learned_at": f.created_at.isoformat() if f.created_at else None,
            # True where this specific belief no longer holds today.
            "since_revised": f.id not in current_ids,
        }
        for f in believed
    ]
    return {
        "as_of": as_of.isoformat(),
        "count": len(facts),
        "current_count": current_count,
        "changed_since": sum(1 for f in facts if f["since_revised"]),
        "learned_since": max(0, current_count - (len(facts) - sum(1 for f in facts if f["since_revised"]))),
        "facts": facts,
    }


# ---- Open loops: commitments waiting to be closed ----

@app.get("/loops")
async def list_loops(status: str = "open", limit: int = 200, user_id: str = Depends(get_current_user)):
    """Commitments by status: "open" (default, most urgent first), or "done",
    "dropped" or "closed" (either), most recently closed first."""
    from agent.open_loops import LIST_STATUSES, list_loops as _list
    if status not in LIST_STATUSES:
        raise HTTPException(status_code=400, detail=f"status must be one of {sorted(LIST_STATUSES)}.")
    return _list(user_id, status, max(1, min(limit, 500)))


def _parse_utc(value: Optional[str]) -> Optional[datetime]:
    """An ISO timestamp from the browser, as the naive UTC the database stores."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=400, detail="due_at must be an ISO 8601 timestamp.")
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


class LoopCreate(BaseModel):
    description: str
    due_hint: Optional[str] = None
    due_at: Optional[str] = None  # ISO; wins over due_hint


@app.post("/loops", status_code=201)
async def create_loop(payload: LoopCreate, user_id: str = Depends(get_current_user)):
    """Add a commitment by hand, rather than waiting for the extractor to hear one."""
    from agent.open_loops import add_open_loop, list_loops as _list
    description = payload.description.strip()
    if not description:
        raise HTTPException(status_code=400, detail="description is required.")
    if len(description) > 500:
        raise HTTPException(status_code=400, detail="description is too long.")
    loop_id = add_open_loop(
        description, user_id, due_hint=(payload.due_hint or None), due_at=_parse_utc(payload.due_at)
    )
    if not loop_id:
        raise HTTPException(status_code=409, detail="You already have an open commitment like this.")
    return next(l for l in _list(user_id, "open") if l["id"] == loop_id)


class LoopUpdate(BaseModel):
    description: Optional[str] = None
    due_at: Optional[str] = None
    clear_due: bool = False  # remove the due date entirely
    reopen: bool = False
    remind_at: Optional[str] = None  # ISO; sets (or moves) its reminder
    clear_remind: bool = False


@app.patch("/loops/{loop_id}")
async def update_loop(loop_id: str, payload: LoopUpdate, user_id: str = Depends(get_current_user)):
    """Reword, reschedule (snooze), clear the date of, remind about, or reopen a commitment."""
    from agent.open_loops import update_loop as _update
    from agent.reminders import set_loop_reminder
    if payload.clear_remind or payload.remind_at is not None:
        remind_at = None if payload.clear_remind else _parse_utc(payload.remind_at)
        if not set_loop_reminder(loop_id, user_id, remind_at):
            raise HTTPException(status_code=404, detail="Open loop not found.")
    kwargs: dict = {}
    if payload.description is not None:
        kwargs["description"] = payload.description[:500]
    if payload.clear_due:
        kwargs["due_at"] = None
    elif payload.due_at is not None:
        kwargs["due_at"] = _parse_utc(payload.due_at)
    if payload.reopen:
        kwargs["status"] = "open"
    updated = _update(loop_id, user_id, **kwargs)
    if updated is None:
        raise HTTPException(status_code=404, detail="Open loop not found.")
    return updated


# ---- Reminders and notifications ----

class ReminderSettingsUpdate(BaseModel):
    enabled: Optional[bool] = None
    digest_enabled: Optional[bool] = None
    digest_hour: Optional[int] = None
    timezone: Optional[str] = None
    review_enabled: Optional[bool] = None
    review_day: Optional[int] = None
    review_hour: Optional[int] = None
    brief_lead_minutes: Optional[int] = None
    followup_enabled: Optional[bool] = None


def _reminder_state(user_id: str) -> dict:
    from agent import push, reminders
    return {
        **reminders.get_settings(user_id),
        "push_available": push.public_key() is not None,
        "devices": push.devices(user_id),
    }


@app.get("/reminders/settings")
async def get_reminder_settings(user_id: str = Depends(get_current_user)):
    """When reminders go out, and which devices receive them."""
    return _reminder_state(user_id)


@app.put("/reminders/settings")
async def put_reminder_settings(payload: ReminderSettingsUpdate, user_id: str = Depends(get_current_user)):
    from agent import reminders
    if payload.timezone is not None and len(payload.timezone) > 64:
        raise HTTPException(status_code=400, detail="Unknown time zone.")
    try:
        reminders.save_settings(user_id, **payload.model_dump(exclude_none=True))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _reminder_state(user_id)


# ---- Knowledge graph (agent/entities.py) ----

@app.get("/entities")
async def entities_index(q: Optional[str] = None, kind: Optional[str] = None, user_id: str = Depends(get_current_user)):
    """Who and what the user's memories are about, most mentioned first."""
    from agent import entities
    return entities.list_entities(user_id, (q or "")[:80] or None, kind)


@app.get("/entities/find")
async def entities_find(name: str, user_id: str = Depends(get_current_user)):
    """The entity a name means, e.g. to link a person to their page."""
    from agent import entities
    return {"id": entities.find(user_id, name[:80])}


@app.post("/entities/scan")
async def entities_scan(user_id: str = Depends(get_current_user)):
    """Read older memories for who and what they mention (one model call per
    15 facts). Run again to continue; `remaining` says how many are left."""
    from agent import entities
    from agent.models import prefer_backup_for_background
    prefer_backup_for_background()
    try:
        return await entities.scan(user_id, limit=60)
    except Exception as e:
        print(f"Entity scan failed: {type(e).__name__}: {str(e)[:160]}")
        raise HTTPException(status_code=503, detail="Couldn't read your memories just now. Try again in a minute.")


@app.get("/entities/{entity_id}")
async def entity_page(entity_id: str, user_id: str = Depends(get_current_user)):
    from agent import entities
    d = entities.detail(user_id, entity_id)
    if not d:
        raise HTTPException(status_code=404, detail="Not found.")
    return d


@app.get("/entities/{entity_id}/summary")
async def entity_summary(entity_id: str, user_id: str = Depends(get_current_user)):
    """A short summary from the entity's current facts, rewritten when they change."""
    from agent import entities
    from agent.models import prefer_backup_for_background
    prefer_backup_for_background()  # the page is waiting on it
    try:
        return {"summary": await entities.summary(user_id, entity_id)}
    except entities.EditError:
        raise HTTPException(status_code=404, detail="Not found.")


@app.get("/entities/{entity_id}/neighbors")
async def entity_neighbors(entity_id: str, user_id: str = Depends(get_current_user)):
    from agent import entities
    n = entities.neighbors(user_id, entity_id)
    if not n:
        raise HTTPException(status_code=404, detail="Not found.")
    return n


class EntityUpdate(BaseModel):
    name: Optional[str] = None
    kind: Optional[str] = None
    remove_alias: Optional[str] = None


@app.patch("/entities/{entity_id}")
async def entity_update(entity_id: str, payload: EntityUpdate, user_id: str = Depends(get_current_user)):
    """Rename (the old name stays as an alias), change the kind, or drop an alias."""
    from agent import entities
    try:
        return entities.update(user_id, entity_id, payload.name, payload.kind, payload.remove_alias)
    except entities.EditError as e:
        raise HTTPException(status_code=404 if str(e) == "not found" else 400, detail=str(e))


class EntityMerge(BaseModel):
    other_id: str


@app.post("/entities/{entity_id}/merge")
async def entity_merge(entity_id: str, payload: EntityMerge, user_id: str = Depends(get_current_user)):
    """Fold `other_id` into this entity: its facts, relations and names move here."""
    from agent import entities
    try:
        return entities.merge(user_id, entity_id, payload.other_id)
    except entities.EditError as e:
        raise HTTPException(status_code=404 if str(e) == "not found" else 400, detail=str(e))


@app.delete("/entities/{entity_id}/facts/{fact_id}")
async def entity_unlink_fact(entity_id: str, fact_id: str, user_id: str = Depends(get_current_user)):
    """This fact isn't about this entity."""
    from agent import entities
    try:
        if not entities.unlink_fact(user_id, entity_id, fact_id):
            raise HTTPException(status_code=404, detail="That fact isn't linked here.")
    except entities.EditError:
        raise HTTPException(status_code=404, detail="Not found.")
    return {"status": "success"}


@app.delete("/entities/{entity_id}")
async def entity_delete(entity_id: str, user_id: str = Depends(get_current_user)):
    """Take an entity out of the graph. Its facts stay."""
    from agent import entities
    try:
        entities.delete(user_id, entity_id)
    except entities.EditError:
        raise HTTPException(status_code=404, detail="Not found.")
    return {"status": "success"}


# ---- WhatsApp (agent/whatsapp.py) ----

@app.get("/channels/whatsapp")
async def whatsapp_status(user_id: str = Depends(get_current_user)):
    """Whether WhatsApp is set up on this server, and this user's link."""
    from agent import whatsapp
    return whatsapp.status(user_id)


@app.post("/channels/whatsapp/link")
async def whatsapp_link_code(user_id: str = Depends(get_current_user)):
    """A one-time code to send from WhatsApp, which links that number to this account."""
    from agent import ratelimit, whatsapp
    if not whatsapp.configured():
        raise HTTPException(status_code=503, detail="WhatsApp isn't set up on this server.")
    if ratelimit.hit(f"wa:new-code:{user_id}", 3600) > 20:
        raise _too_many(3600, "link codes")
    return whatsapp.create_link_code(user_id)


class WhatsAppPrefs(BaseModel):
    reminders_enabled: Optional[bool] = None
    briefs_enabled: Optional[bool] = None


@app.put("/channels/whatsapp")
async def whatsapp_prefs(payload: WhatsAppPrefs, user_id: str = Depends(get_current_user)):
    """Which notifications go to WhatsApp."""
    from agent import whatsapp
    if not whatsapp.update_prefs(user_id, payload.reminders_enabled, payload.briefs_enabled):
        raise HTTPException(status_code=404, detail="WhatsApp isn't linked.")
    return whatsapp.status(user_id)


@app.delete("/channels/whatsapp")
async def whatsapp_unlink(user_id: str = Depends(get_current_user)):
    from agent import whatsapp
    whatsapp.unlink(user_id)
    return whatsapp.status(user_id)


@app.get("/webhooks/whatsapp")
async def whatsapp_verify(request: Request):
    """Meta's one-time check that this endpoint is ours."""
    from agent import whatsapp
    q = request.query_params
    challenge = whatsapp.verify_subscription(q.get("hub.mode"), q.get("hub.verify_token"), q.get("hub.challenge"))
    if challenge is None:
        raise HTTPException(status_code=403, detail="Verification failed.")
    return PlainTextResponse(challenge)


@app.post("/webhooks/whatsapp")
async def whatsapp_webhook(request: Request):
    """Inbound WhatsApp messages. Signed by Meta with the app secret; answered
    at once and processed in the background (Meta retries slow webhooks)."""
    from agent import whatsapp
    from tenancy import system_task
    if not whatsapp.configured():
        raise HTTPException(status_code=404, detail="Not found.")
    raw = await request.body()
    if len(raw) > whatsapp.MAX_BODY:
        raise HTTPException(status_code=413, detail="Too large.")
    if not whatsapp.verify_signature(raw, request.headers.get("x-hub-signature-256")):
        raise HTTPException(status_code=401, detail="Bad signature.")
    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="Not JSON.")
    system_task(whatsapp.process_payload(payload))
    return {"ok": True}


# ---- Meeting briefs (agent/meeting_brief.py) ----

@app.get("/calendar/briefs/next")
async def next_meeting_brief(user_id: str = Depends(get_current_user)):
    """The brief for the next meeting in the coming week, or null."""
    from agent import meeting_brief
    key = meeting_brief.next_key(user_id)
    return await meeting_brief.get_brief(user_id, key) if key else None


@app.get("/calendar/briefs/{key}")
async def get_meeting_brief(key: str, summary: bool = True, user_id: str = Depends(get_current_user)):
    """What Ember knows about the people in one meeting, by its occurrence key."""
    from agent import meeting_brief
    brief = await meeting_brief.get_brief(user_id, key[:64], with_summary=summary)
    if brief is None:
        raise HTTPException(status_code=404, detail="Meeting not found.")
    return brief


class MeetingNoteRequest(BaseModel):
    note: str


@app.put("/calendar/briefs/{key}/note")
async def put_meeting_note(key: str, payload: MeetingNoteRequest, user_id: str = Depends(get_current_user)):
    """The user's note after a meeting. Shown next time it happens, and
    learned from like a chat message (memory pause and blocked topics apply)."""
    from agent import meeting_brief
    from agent.extractor import extract_memories_background
    saved = meeting_brief.save_note(user_id, key[:64], payload.note)
    if saved is None:
        raise HTTPException(status_code=404, detail="Meeting not found.")
    if saved["note"]:
        brief = meeting_brief.build(user_id, key[:64])
        names = [p["name"] for p in (brief or {}).get("people", []) if p.get("key") or p.get("name")]
        text_ = meeting_brief.note_for_memory(saved["title"], names, saved["starts_at"], saved["note"])
        asyncio.create_task(extract_memories_background(text_, user_id, update_profile=False))
    saved.pop("starts_at", None)
    return saved


@app.get("/push/key")
async def push_key(user_id: str = Depends(get_current_user)):
    """The server's public key, which a browser subscribes with."""
    from agent.push import public_key
    return {"public_key": public_key()}


class PushKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscribeRequest(BaseModel):
    endpoint: str
    keys: PushKeys
    label: Optional[str] = None


class PushUnsubscribeRequest(BaseModel):
    endpoint: str


@app.post("/push/subscribe", status_code=201)
async def push_subscribe(payload: PushSubscribeRequest, user_id: str = Depends(get_current_user)):
    from agent import push
    try:
        push.subscribe(user_id, payload.endpoint, payload.keys.p256dh, payload.keys.auth, payload.label)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return _reminder_state(user_id)


@app.post("/push/unsubscribe")
async def push_unsubscribe(payload: PushUnsubscribeRequest, user_id: str = Depends(get_current_user)):
    from agent import push
    push.unsubscribe(user_id, payload.endpoint)
    return _reminder_state(user_id)


@app.delete("/push/devices/{device_id}")
async def push_remove_device(device_id: str, user_id: str = Depends(get_current_user)):
    from agent import push
    if not push.remove_device(user_id, device_id):
        raise HTTPException(status_code=404, detail="Device not found.")
    return _reminder_state(user_id)


@app.post("/push/test")
async def push_test(user_id: str = Depends(get_current_user)):
    """Send a notification now, to see that it arrives."""
    from agent.reminders import notify
    note = await notify(
        user_id, "test", "Notifications are on",
        "This is how Ember's reminders will look.", "/settings",
    )
    return {"pushed": note["pushed"]}


@app.get("/notifications")
async def get_notifications(limit: int = 30, user_id: str = Depends(get_current_user)):
    from agent.reminders import list_notifications
    return list_notifications(user_id, max(1, min(limit, 100)))


class NotificationsRead(BaseModel):
    ids: Optional[List[str]] = None  # None marks all read


@app.post("/notifications/read")
async def read_notifications(payload: NotificationsRead, user_id: str = Depends(get_current_user)):
    from agent.reminders import list_notifications, mark_read
    if payload.ids is not None and len(payload.ids) > 200:
        raise HTTPException(status_code=400, detail="Too many ids.")
    mark_read(user_id, payload.ids)
    return {"unread": list_notifications(user_id, 1)["unread"]}


# ---- Weekly review ----

def _review_week(user_id: str, week: Optional[str]):
    from agent.weekly_review import parse_week
    if not week:
        return None
    try:
        return parse_week(week)
    except ValueError:
        raise HTTPException(status_code=400, detail="week must be a date, YYYY-MM-DD.")


@app.get("/review")
async def get_weekly_review(week: Optional[str] = None, user_id: str = Depends(get_current_user)):
    """The week to review (or the one asked for): what happened, what's open,
    and the user's own review of it."""
    from agent.weekly_review import overview
    return overview(user_id, _review_week(user_id, week))


class ReviewIntention(BaseModel):
    text: str
    commit: bool = True


class ReviewUpdate(BaseModel):
    week: str
    went_well: Optional[str] = None
    to_change: Optional[str] = None
    intentions: Optional[List[ReviewIntention]] = None
    complete: Optional[bool] = None


@app.put("/review")
async def put_weekly_review(payload: ReviewUpdate, user_id: str = Depends(get_current_user)):
    from agent.weekly_review import MAX_NOTE, local_today, monday_of, overview, save_review
    week = _review_week(user_id, payload.week)
    if week > monday_of(local_today(user_id)):
        raise HTTPException(status_code=400, detail="That week hasn't started yet.")
    for note in (payload.went_well, payload.to_change):
        if note is not None and len(note) > MAX_NOTE:
            raise HTTPException(status_code=413, detail=f"Notes are limited to {MAX_NOTE} characters.")
    if payload.intentions is not None and len(payload.intentions) > 10:
        raise HTTPException(status_code=400, detail="Too many priorities.")
    save_review(
        user_id, week,
        went_well=payload.went_well, to_change=payload.to_change,
        intentions=[i.model_dump() for i in payload.intentions] if payload.intentions is not None else None,
        complete=payload.complete,
    )
    return overview(user_id, week)


class ReviewReflectionRequest(BaseModel):
    week: str


@app.post("/review/reflection")
async def weekly_review_reflection(payload: ReviewReflectionRequest, user_id: str = Depends(get_current_user)):
    """Write this week's reflection now. Only for the current week: it reads
    the last seven days."""
    from agent.weekly_review import local_today, monday_of, overview
    week = _review_week(user_id, payload.week)
    if week != monday_of(local_today(user_id)):
        raise HTTPException(status_code=400, detail="A reflection can only be written for the current week.")
    # The user is waiting on this one: try the fast backup model first.
    from agent.models import prefer_backup_for_background
    prefer_backup_for_background()
    made = await reflection_module.generate_weekly_reflection(user_id)
    out = overview(user_id, week)
    out["reflection_written"] = made is not None
    return out


# ---- Calendar ----

CALENDAR_ADDS_PER_HOUR = 10


def _feed_error(e: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(e))


@app.get("/calendar")
async def get_calendar(user_id: str = Depends(get_current_user)):
    """Connected calendars, and whether the commitments feed is on."""
    from agent.calendar_feeds import export_enabled, list_feeds
    return {"feeds": list_feeds(user_id), "export_enabled": export_enabled(user_id)}


class CalendarFeedRequest(BaseModel):
    url: str
    label: Optional[str] = None


@app.post("/calendar/feeds", status_code=201)
async def add_calendar_feed(payload: CalendarFeedRequest, user_id: str = Depends(get_current_user)):
    """Check an iCal link and start following it."""
    from agent import ratelimit
    from agent.calendar_feeds import FeedError, add_feed
    key = f"rl:calendar-add:{user_id}"
    is_blocked, wait = ratelimit.blocked(key, CALENDAR_ADDS_PER_HOUR)
    if is_blocked:
        raise _too_many(wait, "calendars added")
    ratelimit.hit(key, 3600)
    try:
        return await add_feed(user_id, payload.url, payload.label)
    except FeedError as e:
        raise _feed_error(e)


@app.post("/calendar/feeds/{feed_id}/sync")
async def sync_calendar_feed(feed_id: str, user_id: str = Depends(get_current_user)):
    from agent.calendar_feeds import sync_feed
    feed = await sync_feed(feed_id, user_id=user_id)
    if feed is None:
        raise HTTPException(status_code=404, detail="Calendar not found.")
    return feed


@app.delete("/calendar/feeds/{feed_id}")
async def remove_calendar_feed(feed_id: str, user_id: str = Depends(get_current_user)):
    from agent.calendar_feeds import remove_feed
    if not remove_feed(user_id, feed_id):
        raise HTTPException(status_code=404, detail="Calendar not found.")
    return {"status": "removed"}


@app.get("/calendar/agenda")
async def calendar_agenda(days: int = 1, user_id: str = Depends(get_current_user)):
    """Events for the user's next `days` local days, starting today."""
    from agent.calendar_feeds import agenda
    return agenda(user_id, days)


def _public_api_base(request: Request) -> str:
    return (os.getenv("PUBLIC_API_URL") or str(request.base_url)).rstrip("/")


@app.post("/calendar/export")
async def create_calendar_export(request: Request, user_id: str = Depends(get_current_user)):
    """A new secret link to the commitments feed. Any older link stops working."""
    from agent.calendar_feeds import create_export
    token = create_export(user_id)
    return {"url": f"{_public_api_base(request)}/calendar/feed/{token}.ics"}


@app.delete("/calendar/export")
async def delete_calendar_export(user_id: str = Depends(get_current_user)):
    from agent.calendar_feeds import disable_export
    disable_export(user_id)
    return {"status": "off"}


@app.get("/calendar/feed/{token}.ics")
async def calendar_feed(token: str):
    """The commitments feed itself. No sign-in: calendar apps can't, so the
    long random token in the link is the credential."""
    from fastapi import Response
    from agent.calendar_feeds import build_ics, user_for_token
    owner = user_for_token(token)
    if not owner:
        raise HTTPException(status_code=404, detail="Not found.")
    return Response(
        content=build_ics(owner),
        media_type="text/calendar; charset=utf-8",
        headers={"Cache-Control": "private, max-age=900", "Content-Disposition": 'inline; filename="ember.ics"'},
    )


# ---- Privacy Center ----

@app.get("/privacy")
async def privacy_summary(user_id: str = Depends(get_current_user)):
    """What Ember stores for this user, where it is processed, and their settings."""
    from agent.privacy import summary
    return summary(user_id)


class PrivacySettingsUpdate(BaseModel):
    memory_paused: Optional[bool] = None
    blocked_topics: Optional[list[str]] = None
    wellbeing_in_reflection: Optional[bool] = None
    # category -> days to keep memories in it (agent/expiry.py)
    category_retention: Optional[dict[str, int]] = None


@app.put("/privacy/settings")
async def update_privacy_settings(payload: PrivacySettingsUpdate, user_id: str = Depends(get_current_user)):
    """Pause learning, set the topics Ember must never remember, or how long
    to keep memories in a category."""
    from agent.privacy import save_settings
    return save_settings(user_id, payload.memory_paused, payload.blocked_topics, payload.wellbeing_in_reflection,
                         payload.category_retention)


@app.get("/privacy/retention-preview")
async def privacy_retention_preview(category: str, days: int, user_id: str = Depends(get_current_user)):
    """What a retention rule would cover before it is saved."""
    from agent.expiry import MAX_RETENTION_DAYS, retention_preview
    if not category.strip() or not 1 <= days <= MAX_RETENTION_DAYS:
        raise HTTPException(status_code=400, detail=f"category is required and days must be 1-{MAX_RETENTION_DAYS}.")
    return retention_preview(user_id, category[:60], days)


@app.get("/privacy/topic")
async def privacy_topic_matches(q: str, user_id: str = Depends(get_current_user)):
    """Everything stored that mentions a topic: the preview before forgetting it."""
    from agent.privacy import topic_matches
    return topic_matches(user_id, q[:60])


class ForgetTopicRequest(BaseModel):
    topic: str


@app.post("/privacy/forget-topic")
async def privacy_forget_topic(payload: ForgetTopicRequest, user_id: str = Depends(get_current_user)):
    """Delete every fact, workflow and commitment that mentions a topic."""
    from agent.privacy import forget_topic
    topic = " ".join(payload.topic.split())[:60]
    if not topic:
        raise HTTPException(status_code=400, detail="topic is required.")
    return forget_topic(user_id, topic)


# ---- People ----

@app.get("/people")
async def people_list(user_id: str = Depends(get_current_user)):
    """The people Ember has heard about, most recently mentioned first."""
    from agent.people import list_people, unclassified
    return {"people": list_people(user_id), "unclassified": len(unclassified(user_id))}


@app.post("/people/scan")
async def people_scan(user_id: str = Depends(get_current_user)):
    """Find the people among memories stored before Ember labelled them (one model call)."""
    from agent.people import classify_unclassified
    try:
        return await classify_unclassified(user_id)
    except Exception as e:
        print(f"People scan failed: {e}")
        raise HTTPException(status_code=502, detail="Couldn't sort older memories right now. Try again later.")


@app.get("/people/{key}")
async def people_detail(key: str, user_id: str = Depends(get_current_user)):
    from agent.people import person_detail
    person = person_detail(user_id, key)
    if not person:
        raise HTTPException(status_code=404, detail="Person not found.")
    return person


class PersonRename(BaseModel):
    name: str


@app.patch("/people/{key}")
async def people_rename(key: str, payload: PersonRename, user_id: str = Depends(get_current_user)):
    """Rename a person; renaming onto someone already known merges the two."""
    from agent.people import key_of, rename
    if not rename(user_id, key, payload.name[:80]):
        raise HTTPException(status_code=404, detail="Person not found.")
    return {"status": "success", "key": key_of(payload.name)}


@app.delete("/people/{key}")
async def people_forget(key: str, user_id: str = Depends(get_current_user)):
    """Forget everything Ember knows about this person."""
    from agent.people import forget
    deleted = forget(user_id, key)
    if not deleted:
        raise HTTPException(status_code=404, detail="Person not found.")
    return {"status": "success", "deleted": deleted}


# ---- Decision journal ----

def _decision_date(value: Optional[str]) -> Optional[datetime]:
    return _parse_utc(value) if value else None


class DecisionCreate(BaseModel):
    title: str
    context: Optional[str] = None
    options: Optional[str] = None
    expected: Optional[str] = None
    confidence: Optional[int] = None
    review_at: Optional[str] = None  # ISO
    remember: bool = True


# ---- Welcome steps and the user's own settings (agent/onboarding.py) ----
class OnboardingAnswers(BaseModel):
    display_name: str = ""
    work: str = ""
    focus: str = ""
    reply_style: str = ""


class ProfileUpdate(BaseModel):
    display_name: Optional[str] = None
    reply_style: Optional[str] = None


@app.get("/onboarding")
async def onboarding_status(user_id: str = Depends(get_current_user)):
    """Whether to show the welcome steps; existing users count as done."""
    from agent.onboarding import status
    return status(user_id)


@app.post("/onboarding")
async def onboarding_complete(answers: OnboardingAnswers, user_id: str = Depends(get_current_user)):
    """Save the answers and return what Ember took from them."""
    from agent.onboarding import complete, MAX_FIELD
    if any(len(v) > 4 * MAX_FIELD for v in answers.model_dump().values()):
        raise HTTPException(status_code=413, detail="That answer is too long.")
    return await complete(user_id, **answers.model_dump())


@app.get("/onboarding/learned")
async def onboarding_learned(user_id: str = Depends(get_current_user)):
    """What the welcome steps added so far, and whether Ember is still reading them."""
    from agent.onboarding import is_extracting, learned
    return {"extracting": is_extracting(user_id), **learned(user_id)}


@app.post("/onboarding/skip")
async def onboarding_skip(user_id: str = Depends(get_current_user)):
    from agent.onboarding import mark_done
    mark_done(user_id)
    return {"done": True}


@app.get("/me/profile")
async def my_profile(user_id: str = Depends(get_current_user)):
    from agent.onboarding import get_profile
    return get_profile(user_id)


@app.put("/me/profile")
async def update_my_profile(update: ProfileUpdate, user_id: str = Depends(get_current_user)):
    """Change what Ember calls the user and how it replies."""
    from agent.onboarding import save_profile
    try:
        return save_profile(user_id, display_name=update.display_name, reply_style=update.reply_style)
    except LookupError:
        raise HTTPException(status_code=404, detail="Account not found.")


@app.get("/decisions")
async def decisions_list(status: str = "all", user_id: str = Depends(get_current_user)):
    """Decisions (all | open | due | reviewed), due for review first, with calibration."""
    from agent.decisions import calibration, list_decisions
    if status not in {"all", "open", "due", "reviewed"}:
        raise HTTPException(status_code=400, detail="status must be all, open, due or reviewed.")
    return {"decisions": list_decisions(user_id, status), "calibration": calibration(user_id)}


@app.post("/decisions", status_code=201)
async def decisions_create(payload: DecisionCreate, user_id: str = Depends(get_current_user)):
    from agent.decisions import create
    try:
        return create(
            user_id, payload.title, payload.context, payload.options, payload.expected,
            payload.confidence, _decision_date(payload.review_at), payload.remember,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


class DecisionUpdate(BaseModel):
    title: Optional[str] = None
    context: Optional[str] = None
    options: Optional[str] = None
    expected: Optional[str] = None
    confidence: Optional[int] = None
    review_at: Optional[str] = None
    clear_review: bool = False


@app.patch("/decisions/{decision_id}")
async def decisions_update(decision_id: str, payload: DecisionUpdate, user_id: str = Depends(get_current_user)):
    from agent.decisions import update
    fields = payload.model_dump(exclude={"review_at", "clear_review"})
    if payload.clear_review:
        fields["review_at"] = None
    elif payload.review_at is not None:
        fields["review_at"] = _parse_utc(payload.review_at)
    updated = update(user_id, decision_id, **fields)
    if not updated:
        raise HTTPException(status_code=404, detail="Decision not found.")
    return updated


class DecisionReview(BaseModel):
    outcome: Optional[str] = None
    rating: str  # better | as_expected | worse
    lesson: Optional[str] = None
    remember_lesson: bool = True


@app.post("/decisions/{decision_id}/review")
async def decisions_review(decision_id: str, payload: DecisionReview, user_id: str = Depends(get_current_user)):
    """Record how a decision turned out, and what it taught."""
    from agent.decisions import review
    try:
        reviewed = review(user_id, decision_id, payload.outcome, payload.rating, payload.lesson, payload.remember_lesson)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not reviewed:
        raise HTTPException(status_code=404, detail="Decision not found.")
    return reviewed


@app.delete("/decisions/{decision_id}")
async def decisions_delete(decision_id: str, user_id: str = Depends(get_current_user)):
    """Delete a decision, and the memories written from it."""
    from agent.decisions import delete
    if not delete(user_id, decision_id):
        raise HTTPException(status_code=404, detail="Decision not found.")
    return {"status": "success"}


# ---- Wellbeing ----

def _local_day(day: Optional[str]):
    from datetime import date as _date
    try:
        return _date.fromisoformat(day) if day else datetime.utcnow().date()
    except ValueError:
        raise HTTPException(status_code=400, detail="day must be YYYY-MM-DD.")


@app.get("/wellbeing")
async def wellbeing_overview(today: Optional[str] = None, days: int = 30, user_id: str = Depends(get_current_user)):
    """Recent check-ins and their patterns. `today` is the user's local date."""
    from agent.wellbeing import overview
    from agent.privacy import get_settings
    out = overview(user_id, _local_day(today), max(7, min(days, 90)))
    out["in_reflection"] = get_settings(user_id)["wellbeing_in_reflection"]
    return out


class CheckinPayload(BaseModel):
    day: str  # the user's local date, YYYY-MM-DD
    mood: Optional[int] = None
    energy: Optional[int] = None
    stress: Optional[int] = None
    sleep_hours: Optional[float] = None
    tags: list[str] = []
    note: Optional[str] = None


@app.put("/wellbeing/checkin")
async def wellbeing_checkin(payload: CheckinPayload, user_id: str = Depends(get_current_user)):
    """Save one day's check-in (replacing that day's, if any)."""
    from agent.wellbeing import upsert
    try:
        return upsert(user_id, payload.day, payload.mood, payload.energy, payload.stress,
                      payload.sleep_hours, payload.tags, payload.note)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/wellbeing/checkin/{day}")
async def wellbeing_delete(day: str, user_id: str = Depends(get_current_user)):
    from agent.wellbeing import delete
    if not delete(user_id, _local_day(day).isoformat()):
        raise HTTPException(status_code=404, detail="No check-in that day.")
    return {"status": "success"}


@app.get("/brief")
async def daily_brief(tz: int = 0, user_id: str = Depends(get_current_user)):
    """Everything worth a look today in one response. `tz` is the browser's
    Date.getTimezoneOffset() in minutes, so "today" is the user's today."""
    from agent.brief import build_brief
    return build_brief(user_id, tz_offset_minutes=max(-840, min(tz, 840)))


class LoopResolution(BaseModel):
    status: str  # done | dropped


@app.post("/loops/{loop_id}/resolve")
async def resolve_loop(
    loop_id: str, payload: LoopResolution, user_id: str = Depends(get_current_user)
):
    """Close a commitment — finished, or deliberately let go."""
    from agent.open_loops import resolve
    if payload.status not in {"done", "dropped"}:
        raise HTTPException(status_code=400, detail="status must be done or dropped.")
    if not resolve(loop_id, payload.status, user_id):
        raise HTTPException(status_code=404, detail="Open loop not found.")
    return {"status": "success", "resolution": payload.status}


# ---- Belief revision: what changed, and which version is true ----

def _fact_brief(f) -> dict:
    """The shape every revision/history response returns a fact in."""
    return {
        "id": f.id,
        "fact": f.fact,
        "category": f.category,
        "entity": f.entity,
        "confidence": f.confidence,
        "status": f.status or "active",
        "created_at": f.created_at.isoformat() if f.created_at else None,
        "timestamp": f.timestamp.isoformat() if f.timestamp else None,
        "superseded_at": f.superseded_at.isoformat() if f.superseded_at else None,
        "supersedes_id": f.supersedes_id,
    }


@app.get("/memory/changes")
async def list_changes(limit: int = 100, user_id: str = Depends(get_current_user)):
    """Every belief that replaced an earlier one, newest first: the timeline of
    how Ember's picture of the user changed. Unlike /memory/revisions this
    includes changes already confirmed, and each says whether it still awaits
    review."""
    from database import SemanticFact
    limit = max(1, min(limit, 500))
    with SessionLocal() as db:
        revised = (
            db.query(SemanticFact)
            .filter(SemanticFact.user_id == user_id, SemanticFact.supersedes_id.isnot(None))
            .order_by(SemanticFact.created_at.desc())
            .limit(limit)
            .all()
        )
        if not revised:
            return []
        previous = {
            f.id: f
            for f in db.query(SemanticFact)
            .filter(SemanticFact.id.in_([r.supersedes_id for r in revised]))
            .all()
        }
        return [
            {
                "current": _fact_brief(r),
                "previous": _fact_brief(previous[r.supersedes_id]),
                "pending_review": r.revision_ack is not True,
            }
            for r in revised
            if r.supersedes_id in previous
        ]


@app.get("/memory/revisions")
async def list_revisions(user_id: str = Depends(get_current_user)):
    """Beliefs that changed and haven't been confirmed yet — the garden's
    "this changed" review. Ember has already acted on the newer version; this
    is the user's chance to say it got it backwards."""
    from database import SemanticFact
    with SessionLocal() as db:
        revised = (
            db.query(SemanticFact)
            .filter(
                SemanticFact.user_id == user_id,
                SemanticFact.supersedes_id.isnot(None),
                SemanticFact.revision_ack.isnot(True),
            )
            .order_by(SemanticFact.created_at.desc())
            .all()
        )
        if not revised:
            return []

        previous = {
            f.id: f
            for f in db.query(SemanticFact)
            .filter(SemanticFact.id.in_([r.supersedes_id for r in revised]))
            .all()
        }
        return [
            {"current": _fact_brief(r), "previous": _fact_brief(previous[r.supersedes_id])}
            for r in revised
            if r.supersedes_id in previous
        ]


@app.get("/memory/facts/{fact_id}/history")
async def get_fact_history(fact_id: str, user_id: str = Depends(get_current_user)):
    """Every version of one belief, oldest first — the timeline behind a fact."""
    from database import SemanticFact
    with SessionLocal() as db:
        fact = (
            db.query(SemanticFact)
            .filter(SemanticFact.id == fact_id, SemanticFact.user_id == user_id)
            .first()
        )
        if not fact:
            raise HTTPException(status_code=404, detail="Memory not found.")

        # Walk forward to the newest version, then back down the chain. The
        # `seen` guard is not paranoia: a keep_old resolve relinks rows, and a
        # cycle here would hang the request.
        seen = {fact.id}
        newest = fact
        while True:
            nxt = (
                db.query(SemanticFact)
                .filter(
                    SemanticFact.supersedes_id == newest.id,
                    SemanticFact.user_id == user_id,
                )
                .first()
            )
            if not nxt or nxt.id in seen:
                break
            seen.add(nxt.id)
            newest = nxt

        chain = [newest]
        cursor = newest
        while cursor.supersedes_id:
            prev = (
                db.query(SemanticFact)
                .filter(
                    SemanticFact.id == cursor.supersedes_id,
                    SemanticFact.user_id == user_id,
                )
                .first()
            )
            if not prev or prev.id in {c.id for c in chain}:
                break
            chain.append(prev)
            cursor = prev

        return [_fact_brief(f) for f in reversed(chain)]


class RevisionResolution(BaseModel):
    choice: str  # keep_new | keep_old | both


@app.post("/memory/facts/{fact_id}/resolve")
async def resolve_revision(
    fact_id: str, payload: RevisionResolution, user_id: str = Depends(get_current_user)
):
    """Settle a detected contradiction. `fact_id` is the newer fact.

    keep_new — the change is right; the old version stays as history.
    keep_old  — Ember got it backwards; roll the belief back.
    both      — both are true after all; the supersede link becomes a plain
                relation and neither version is hidden.
    """
    if payload.choice not in {"keep_new", "keep_old", "both"}:
        raise HTTPException(status_code=400, detail="choice must be keep_new, keep_old, or both.")

    from database import SemanticFact
    with SessionLocal() as db:
        new = (
            db.query(SemanticFact)
            .filter(SemanticFact.id == fact_id, SemanticFact.user_id == user_id)
            .first()
        )
        if not new or not new.supersedes_id:
            raise HTTPException(status_code=404, detail="No pending revision for this memory.")
        old = (
            db.query(SemanticFact)
            .filter(SemanticFact.id == new.supersedes_id, SemanticFact.user_id == user_id)
            .first()
        )
        if not old:
            raise HTTPException(status_code=404, detail="Superseded memory not found.")

        if payload.choice == "keep_new":
            old.status = "superseded"
            old.superseded_at = old.superseded_at or datetime.utcnow()
        elif payload.choice == "keep_old":
            # Reverse the direction rather than deleting anything: the user's
            # correction is itself part of the record.
            old.status = "active"
            old.superseded_at = None
            new.status = "superseded"
            new.superseded_at = datetime.utcnow()
            new.supersedes_id = None
            old.supersedes_id = new.id
            old.revision_ack = True
        else:  # both
            old.status = "active"
            old.superseded_at = None

        new.revision_ack = True
        db.commit()
        return {"status": "success", "choice": payload.choice}


# How much of each surrounding message to send back with a provenance
# click-through — enough to recognize the moment, not a whole transcript.
SOURCE_EXCERPT_CHARS = 1200


@app.get("/memory/facts/{fact_id}/source")
async def get_memory_source(fact_id: str, user_id: str = Depends(get_current_user)):
    """The conversation moment a memory was learned in — the click-through
    behind a provenance chip, answering "why do you know this?".

    Returns the memory plus a short window of messages around the point it was
    extracted. Memories stored before session provenance existed, or whose
    thread has since been deleted, resolve to an empty window instead of a 404:
    the memory itself is still worth showing, we just can't cite it.
    """
    from database import SemanticFact, ProceduralWorkflow

    with SessionLocal() as db:
        memory_type = "semantic"
        record = (
            db.query(SemanticFact)
            .filter(SemanticFact.id == fact_id, SemanticFact.user_id == user_id)
            .first()
        )
        if record:
            content = record.fact
            category, entity = record.category, record.entity
        else:
            memory_type = "procedural"
            record = (
                db.query(ProceduralWorkflow)
                .filter(ProceduralWorkflow.id == fact_id, ProceduralWorkflow.user_id == user_id)
                .first()
            )
            if not record:
                raise HTTPException(status_code=404, detail="Memory not found.")
            content = record.description or record.name
            category, entity = None, record.name

        # Anchor on the *origin*, not `timestamp`/`session_id` — those track the
        # latest reinforcement (dedup, correction, garden "keep" all bump them),
        # so citing them would point at the wrong moment for any fact Ember has
        # heard more than once.
        learned_at = record.created_at or record.timestamp
        origin_session_id = record.origin_session_id or record.session_id

        payload = {
            "id": record.id,
            "memory_type": memory_type,
            "content": content,
            "category": category,
            "entity": entity,
            "confidence": record.confidence,
            "timestamp": learned_at.isoformat() if learned_at else None,
            "last_reinforced": record.timestamp.isoformat() if record.timestamp else None,
            "session_id": origin_session_id,
            "session_title": None,
            "messages": [],
            # "mcp:Cursor" when an AI tool stored it over MCP rather than chat.
            "learned_via": getattr(record, "learned_via", None),
        }

        if not origin_session_id:
            return payload

        session = db.query(ChatSession).filter(ChatSession.id == origin_session_id).first()
        # A thread owned by someone else can't be this user's provenance; treat
        # it as uncitable rather than leaking its messages.
        if session:
            if session.user_id != user_id:
                payload["session_id"] = None
                return payload
            payload["session_title"] = session.title

        messages = (
            db.query(ChatMessage)
            .filter(ChatMessage.session_id == origin_session_id)
            .order_by(ChatMessage.timestamp.asc())
            .all()
        )
        if not messages:
            return payload

        # Extraction runs as a background task, so the memory's timestamp lands
        # slightly *after* the message that produced it — anchor on the last
        # message at or before it, then include one either side for context.
        anchor_idx = 0
        if learned_at:
            for i, m in enumerate(messages):
                if m.timestamp and m.timestamp <= learned_at:
                    anchor_idx = i
                else:
                    break

        window = messages[max(0, anchor_idx - 1): anchor_idx + 2]
        payload["messages"] = [
            {
                "id": m.id,
                "role": m.role,
                "content": (m.content or "")[:SOURCE_EXCERPT_CHARS],
                "truncated": len(m.content or "") > SOURCE_EXCERPT_CHARS,
                "timestamp": m.timestamp.isoformat() if m.timestamp else None,
                "is_anchor": m.id == messages[anchor_idx].id,
            }
            for m in window
        ]
        return payload


@app.get("/memory/fading")
async def list_fading_memories(user_id: str = Depends(get_current_user)):
    """Memories quietly weakening — not yet gone, worth a deliberate keep/release
    instead of letting the decay sweep silently prune them."""
    from database import SemanticFact, active_facts_clause
    from sqlalchemy import or_
    with SessionLocal() as db:
        facts = (
            db.query(SemanticFact)
            .filter(
                SemanticFact.user_id == user_id,
                SemanticFact.pinned.isnot(True),
                active_facts_clause(),
                or_(SemanticFact.confidence < FADING_THRESHOLD, SemanticFact.strength < FADING_THRESHOLD),
            )
            .order_by(SemanticFact.last_accessed.asc())
            .all()
        )
        return [
            {
                "id": f.id,
                "fact": f.fact,
                "category": f.category,
                "entity": f.entity,
                "confidence": f.confidence,
                "strength": f.strength,
                "last_accessed": f.last_accessed.isoformat() if f.last_accessed else None,
                "timestamp": f.timestamp.isoformat() if f.timestamp else None,
                "pinned": bool(f.pinned)
            }
            for f in facts
        ]

@app.post("/memory/facts/{fact_id}/keep")
async def keep_fading_memory(fact_id: str, user_id: str = Depends(get_current_user)):
    """A one-time reinforcement, not a permanent exemption like pinning —
    resets the decay clock because the user said 'not yet, this still matters'.
    Mirrors agent/resurfacing.py's react() 'helpful' reinforcement."""
    from database import SemanticFact
    with SessionLocal() as db:
        fact = db.query(SemanticFact).filter(SemanticFact.id == fact_id, SemanticFact.user_id == user_id).first()
        if not fact:
            raise HTTPException(status_code=404, detail="Memory not found.")
        now = datetime.utcnow()
        # Clear the fading threshold with real margin — "keep" should reliably
        # resolve the review, not leave it teetering right back into the list.
        fact.confidence = min(1.0, max((fact.confidence or 0.5) + 0.15, FADING_THRESHOLD + 0.2))
        fact.strength = min(1.0, max((fact.strength or 0.5) + 0.15, FADING_THRESHOLD + 0.2))
        fact.last_accessed = now
        fact.timestamp = now
        db.commit()
    return {"status": "success"}

# ---- Chat Export ----
@app.get("/chats/{session_id}/export")
async def export_chat(session_id: str, format: str = "md", user_id: str = Depends(get_current_user)):
    """Export chat history as markdown or JSON."""
    with SessionLocal() as db:
        _assert_owns_thread(db, session_id, user_id)
        messages = db.query(ChatMessage).filter(
            ChatMessage.session_id == session_id
        ).order_by(ChatMessage.timestamp.asc()).all()
        
        if format == "json":
            return [
                {"role": m.role, "content": m.content, "timestamp": m.timestamp.isoformat()}
                for m in messages
            ]
        
        # Markdown format
        md = f"# Chat Export\n\nThread: `{session_id}`\nExported: {datetime.utcnow().isoformat()}\n\n---\n\n"
        for m in messages:
            role_label = "User" if m.role == "user" else "Assistant"
            ts = m.timestamp.strftime("%Y-%m-%d %H:%M") if m.timestamp else ""
            md += f"### {role_label}\n*{ts}*\n\n{m.content}\n\n---\n\n"
        
        return PlainTextResponse(
            content=md,
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="chat_{session_id[:8]}.md"'}
        )

# ---- Memory Consolidation ----
@app.post("/admin/consolidate")
async def trigger_consolidation(user_id: str = Depends(get_current_user)):
    """Trigger memory consolidation: sensory→episodic + decay. A global maintenance
    sweep (not scoped to one user's data) — auth just ensures it's not a public
    unauthenticated trigger."""
    consolidated = await consolidate_sensory_to_episodic()
    decay_result = await decay_low_confidence_memories()
    return {
        "consolidated_sessions": consolidated,
        "decay": decay_result
    }

# ---- Proactive Resurfacing (the "I remembered this…" moment) ----
@app.get("/resurfacing/pending")
async def resurfacing_pending(user_id: str = Depends(get_current_user)):
    """
    The current proactive nudge for the user. Returns an existing un-reacted nudge
    if one is waiting; otherwise generates one when the frequency gate is open.
    Returns {"nudge": null} when there's nothing worth surfacing right now.
    """
    existing = resurfacing.get_pending(user_id)
    if existing:
        return {"nudge": existing}
    nudge = await resurfacing.generate_resurfacing(user_id, force=False)
    return {"nudge": nudge}


class ResurfacingGenerateRequest(BaseModel):
    force: bool = True


@app.post("/resurfacing/generate")
async def resurfacing_generate(body: ResurfacingGenerateRequest = ResurfacingGenerateRequest(), user_id: str = Depends(get_current_user)):
    """Manually generate a nudge (bypasses the once-a-day gate when force=true)."""
    nudge = await resurfacing.generate_resurfacing(user_id, force=body.force)
    return {"nudge": nudge}


class ResurfacingReactRequest(BaseModel):
    reaction: str  # "helpful" | "not_now" | "forget"


@app.post("/resurfacing/{event_id}/react")
async def resurfacing_react(event_id: str, body: ResurfacingReactRequest, user_id: str = Depends(get_current_user)):
    """Record the user's response; reinforces or releases the source memory."""
    return resurfacing.react(event_id, body.reaction, user_id)


# ---- Weekly Reflection (the digest that shows consolidation across a week) ----
from agent import reflection as reflection_module


@app.get("/reflection/latest")
async def reflection_latest(user_id: str = Depends(get_current_user)):
    """This user's most recent weekly digest, or {"reflection": null} if none yet."""
    return {"reflection": reflection_module.get_latest(user_id)}


@app.post("/reflection/generate")
async def reflection_generate(user_id: str = Depends(get_current_user)):
    """Manually generate this week's reflection now (for testing, or an
    explicit "reflect on my week" action) rather than waiting for the
    hourly background sweep."""
    reflection = await reflection_module.generate_weekly_reflection(user_id)
    return {"reflection": reflection}


# ---- PDF Export ----
class PdfExportRequest(BaseModel):
    title: str = "Ember conversation"
    messages: list[dict] = []


def _export_reminder_settings(user_id: str) -> dict:
    from agent.reminders import get_settings
    return get_settings(user_id)


def _export_calendars(user_id: str) -> dict:
    """Which calendars are connected, by name and host. The links themselves
    are secrets and stay out of the file."""
    from agent.calendar_feeds import export_enabled, list_feeds
    return {
        "feeds": [{"label": f["label"], "host": f["host"]} for f in list_feeds(user_id)],
        "commitments_feed_on": export_enabled(user_id),
    }


def _export_reviews(user_id: str) -> list:
    from database import WeeklyReview
    from agent.weekly_review import _serialize as serialize_review
    with SessionLocal() as db:
        rows = db.query(WeeklyReview).filter(WeeklyReview.user_id == user_id).order_by(WeeklyReview.week_start).all()
        return [serialize_review(r) for r in rows]


def _export_notifications(user_id: str) -> list:
    from agent.reminders import list_notifications
    return list_notifications(user_id, 1000)["items"]


@app.get("/export/data")
async def export_user_data(user_id: str = Depends(get_current_user)):
    """Download everything Ember remembers about this user as a single JSON file."""
    from fastapi import Response
    from database import SemanticFact, ProceduralWorkflow, OpenLoop, Decision, WellbeingCheckin, MeetingBrief
    from agent.decisions import serialize as serialize_decision
    from agent.open_loops import _serialize as serialize_loop
    from agent.wellbeing import serialize as serialize_checkin
    from agent.whatsapp import status as whatsapp_status
    from agent.entities import list_entities as entities_list

    wa = whatsapp_status(user_id)["linked"]
    with SessionLocal() as db:
        user = db.query(User).filter(User.id == user_id).first()
        projects = db.query(Project).filter(Project.user_id == user_id).all()
        sessions = db.query(ChatSession).filter(ChatSession.user_id == user_id).all()
        session_ids = [s.id for s in sessions]
        messages = (
            db.query(ChatMessage).filter(ChatMessage.session_id.in_(session_ids)).all()
            if session_ids else []
        )
        facts = db.query(SemanticFact).filter(SemanticFact.user_id == user_id).all()
        workflows = db.query(ProceduralWorkflow).filter(ProceduralWorkflow.user_id == user_id).all()

        bundle = {
            "exported_at": datetime.utcnow().isoformat(),
            "account": {
                "id": user.id, "email": user.email,
                "display_name": user.display_name, "reply_style": user.reply_style,
            } if user else None,
            "projects": [
                {"id": p.id, "title": p.title, "description": p.description, "instructions": p.instructions}
                for p in projects
            ],
            "chats": [
                {
                    "id": s.id,
                    "title": s.title,
                    "project_id": s.project_id,
                    "messages": [
                        {"role": m.role, "content": m.content, "timestamp": m.timestamp.isoformat() if m.timestamp else None}
                        for m in messages if m.session_id == s.id
                    ],
                }
                for s in sessions
            ],
            "semantic_facts": [
                {"fact": f.fact, "category": f.category, "entity": f.entity, "confidence": f.confidence}
                for f in facts
            ],
            "procedural_workflows": [
                {"name": w.name, "description": w.description, "steps": w.steps}
                for w in workflows
            ],
            "commitments": [serialize_loop(l) for l in db.query(OpenLoop).filter(OpenLoop.user_id == user_id).all()],
            "reminder_settings": _export_reminder_settings(user_id),
            "notifications": _export_notifications(user_id),
            "weekly_reviews": _export_reviews(user_id),
            "calendars": _export_calendars(user_id),
            "whatsapp": {"linked": wa["label"], "linked_at": wa["linked_at"]} if wa else None,
            "entities": [
                {"name": e["name"], "kind": e["kind"], "aliases": e["aliases"]}
                for e in entities_list(user_id)
            ],
            "meeting_notes": [
                {"title": b.title, "starts_at": b.starts_at.isoformat() if b.starts_at else None, "note": b.note}
                for b in db.query(MeetingBrief).filter(MeetingBrief.user_id == user_id, MeetingBrief.note.isnot(None)).all()
            ],
            "decisions": [serialize_decision(d) for d in db.query(Decision).filter(Decision.user_id == user_id).all()],
            "wellbeing_checkins": [
                serialize_checkin(c)
                for c in db.query(WellbeingCheckin).filter(WellbeingCheckin.user_id == user_id).order_by(WellbeingCheckin.day).all()
            ],
        }

    return Response(
        content=json.dumps(bundle, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="ember-data-export.json"'},
    )


class ImportMessage(BaseModel):
    role: str
    content: str
    timestamp: Optional[str] = None

class ImportChat(BaseModel):
    id: Optional[str] = None
    title: Optional[str] = "Imported chat"
    project_id: Optional[str] = None
    messages: list[ImportMessage] = []

class ImportProject(BaseModel):
    id: Optional[str] = None
    title: str
    description: Optional[str] = ""
    instructions: Optional[str] = ""

class ImportFact(BaseModel):
    fact: str
    category: Optional[str] = ""
    entity: Optional[str] = ""
    confidence: Optional[float] = 1.0

class ImportWorkflow(BaseModel):
    name: str
    description: Optional[str] = ""
    steps: list[str] = []
    confidence: Optional[float] = 1.0

class ImportBundle(BaseModel):
    projects: list[ImportProject] = []
    chats: list[ImportChat] = []
    semantic_facts: list[ImportFact] = []
    procedural_workflows: list[ImportWorkflow] = []


@app.post("/import/data")
async def import_user_data(bundle: ImportBundle, user_id: str = Depends(get_current_user)):
    """Replay a previously-exported bundle back into this account — for
    restoring after switching devices, not a destructive replace. Always
    mints fresh ids and writes under the importing user; never trusts the
    bundle's own account/user info. Additive only: existing data is never
    touched. Known limitation: semantic facts dedupe for free via
    MemoryStore.add_semantic, but chats/projects don't, so importing the
    same file twice will duplicate chats/projects (not facts)."""
    project_id_map: dict[str, str] = {}
    imported = {"projects": 0, "chats": 0, "messages": 0, "semantic_facts": 0, "procedural_workflows": 0}

    with SessionLocal() as db:
        for p in bundle.projects:
            new_project = new_id()
            if p.id:
                project_id_map[p.id] = new_project
            db.add(Project(
                id=new_project, user_id=user_id, title=p.title or "Imported project",
                description=p.description or "", instructions=p.instructions or "",
            ))
            imported["projects"] += 1

        for c in bundle.chats:
            new_session_id = new_id()
            new_project_id = project_id_map.get(c.project_id) if c.project_id else None
            db.add(ChatSession(id=new_session_id, user_id=user_id, title=c.title or "Imported chat", project_id=new_project_id))
            for m in c.messages:
                ts = None
                if m.timestamp:
                    try:
                        ts = datetime.fromisoformat(m.timestamp)
                    except ValueError:
                        ts = None
                db.add(ChatMessage(
                    id=new_id(), session_id=new_session_id, role=m.role, content=m.content,
                    timestamp=ts or datetime.utcnow(),
                ))
                imported["messages"] += 1
            imported["chats"] += 1

        db.commit()

    for f in bundle.semantic_facts:
        MemoryStore.add_semantic(f.fact, f.category or "", f.entity or "", user_id=user_id, confidence=f.confidence or 1.0)
        imported["semantic_facts"] += 1

    for w in bundle.procedural_workflows:
        MemoryStore.add_procedural(w.name, w.description or "", w.steps or [], user_id=user_id, confidence=w.confidence or 1.0)
        imported["procedural_workflows"] += 1

    return {"status": "success", "imported": imported}


@app.post("/export/pdf")
async def export_pdf(req: PdfExportRequest, user_id: str = Depends(get_current_user)):
    """Render a conversation to a downloadable PDF."""
    from fastapi import Response
    from pdf_export import build_chat_pdf
    data = build_chat_pdf(req.title, req.messages)
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="ember-conversation.pdf"'},
    )


# ---- Ember Flower API ----
from database import UserConnection, AmbientEvent, FlowerSettings

@app.get("/flower/connections")
async def get_flower_connections(user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        conns = db.query(UserConnection).filter(UserConnection.user_id == user_id).all()
        return [{"provider": c.provider, "status": c.status, "last_synced": c.last_synced.isoformat() if c.last_synced else None} for c in conns]

class ConnectRequest(BaseModel):
    provider: str
    token: str | None = None

@app.post("/flower/connect")
async def connect_flower_service(req: ConnectRequest, user_id: str = Depends(get_current_user)):
    """Endpoint to save connection data, scoped to this user."""
    with SessionLocal() as db:
        existing = db.query(UserConnection).filter_by(provider=req.provider, user_id=user_id).first()
        token = req.token or "mock_token"
        if existing:
            existing.status = "connected"
            if req.token:
                existing.access_token = token
            existing.last_synced = datetime.utcnow()
        else:
            conn = UserConnection(
                id=new_id(),
                user_id=user_id,
                provider=req.provider,
                access_token=token,
                status="connected"
            )
            db.add(conn)
        db.commit()
    return {"status": "success", "provider": req.provider}

@app.post("/flower/sync")
async def force_sync_flower(user_id: str = Depends(get_current_user)):
    """Manually force sync all of this user's connected services."""
    from agent.flower import sync_user_connections
    await sync_user_connections(user_id)
    return {"status": "success"}

@app.get("/flower/feed")
async def get_flower_feed(user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        events = db.query(AmbientEvent).filter(AmbientEvent.user_id == user_id).order_by(AmbientEvent.timestamp.desc()).limit(20).all()
        return [
            {
                "id": e.id,
                "provider": e.provider,
                "summary": e.event_summary,
                "timestamp": e.timestamp.isoformat() if e.timestamp else None
            } for e in events
        ]

@app.delete("/flower/feed")
async def clear_flower_feed(user_id: str = Depends(get_current_user)):
    """Clear this user's ambient event history."""
    with SessionLocal() as db:
        db.query(AmbientEvent).filter(AmbientEvent.user_id == user_id).delete(synchronize_session=False)
        db.commit()
    return {"status": "success"}

@app.get("/flower/notion/dashboard")
async def get_notion_dashboard(user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        connection = db.query(UserConnection).filter_by(provider="notion", status="connected", user_id=user_id).first()
        if not connection or not connection.access_token:
            return {"error": "Notion not connected"}
            
        import httpx
        headers = {
            "Authorization": f"Bearer {connection.access_token}",
            "Notion-Version": "2022-06-28",
            "Content-Type": "application/json"
        }
        
        async with httpx.AsyncClient() as client:
            res = await client.post(
                "https://api.notion.com/v1/search",
                headers=headers,
                json={
                    "sort": {"direction": "descending", "timestamp": "last_edited_time"},
                    "page_size": 20
                }
            )
            
            if res.status_code != 200:
                return {"error": "Failed to fetch from Notion API", "details": res.text}
                
            data = res.json()
            
            databases = []
            pages = []
            
            for item in data.get("results", []):
                obj_type = item.get("object")
                title = "Untitled"
                
                if "properties" in item:
                    for prop_name, prop_data in item["properties"].items():
                        if prop_data.get("type") == "title":
                            title_arr = prop_data.get("title", [])
                            if title_arr:
                                title = title_arr[0].get("plain_text", title)
                            break
                elif "title" in item:
                    title_arr = item.get("title", [])
                    if title_arr:
                        title = title_arr[0].get("plain_text", title)
                
                url = item.get("url", "")
                last_edited = item.get("last_edited_time")
                
                entry = {
                    "id": item.get("id"),
                    "title": title,
                    "url": url,
                    "last_edited": last_edited
                }
                
                if obj_type == "database":
                    databases.append(entry)
                elif obj_type == "page":
                    pages.append(entry)
            
            return {
                "status": "success",
                "databases": databases,
                "recent_pages": pages
            }

@app.post("/auth/spotify/start")
async def spotify_start(user_id: str = Depends(get_current_user)):
    """Where to send the browser to connect Spotify.

    Called with the normal Authorization header, so the session token never
    goes into a URL. The OAuth `state` is a separate token that lasts ten
    minutes and only works for this callback: Spotify, browser history and
    access logs all see the state, so it mustn't be worth anything else."""
    import urllib.parse
    from agent.auth import mint_purpose_token

    client_id = os.getenv("SPOTIFY_CLIENT_ID")
    backend_url = os.getenv("BACKEND_URL", "http://localhost:8080")
    redirect_uri = f"{backend_url}/auth/spotify/callback"
    if not client_id:
        raise HTTPException(status_code=503, detail="Spotify isn't available on this Ember yet.")

    scope = "user-read-recently-played"
    query = urllib.parse.urlencode({
        "response_type": "code",
        "client_id": client_id,
        "scope": scope,
        "redirect_uri": redirect_uri,
        "state": mint_purpose_token(user_id, "spotify_oauth", minutes=10),
    })
    return {"url": f"https://accounts.spotify.com/authorize?{query}"}

@app.get("/auth/spotify/callback")
async def spotify_callback(code: str, state: str):
    import base64, httpx
    import jwt as pyjwt
    from fastapi.responses import RedirectResponse
    from agent.auth import verify_purpose_token

    try:
        user_id = verify_purpose_token(state, "spotify_oauth")
    except pyjwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Invalid or expired session.")

    client_id = os.getenv("SPOTIFY_CLIENT_ID")
    client_secret = os.getenv("SPOTIFY_CLIENT_SECRET")
    backend_url = os.getenv("BACKEND_URL", "http://localhost:8080")
    frontend_url = os.getenv("FRONTEND_URL", "http://localhost:3000")
    redirect_uri = f"{backend_url}/auth/spotify/callback"

    auth_str = f"{client_id}:{client_secret}"
    b64_auth_str = base64.b64encode(auth_str.encode()).decode()

    async with httpx.AsyncClient() as client:
        res = await client.post(
            "https://accounts.spotify.com/api/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri
            },
            headers={
                "Authorization": f"Basic {b64_auth_str}",
                "Content-Type": "application/x-www-form-urlencoded"
            }
        )
        if res.status_code == 200:
            token_data = res.json()
            access_token = token_data.get("access_token")
            with SessionLocal() as db:
                existing = db.query(UserConnection).filter_by(provider="spotify", user_id=user_id).first()
                if existing:
                    existing.status = "connected"
                    existing.access_token = access_token
                    existing.last_synced = datetime.utcnow()
                else:
                    conn = UserConnection(
                        id=new_id(),
                        user_id=user_id,
                        provider="spotify",
                        access_token=access_token,
                        status="connected"
                    )
                    db.add(conn)
                db.commit()
            return RedirectResponse(f"{frontend_url}/flower/dashboard")
        return {"error": "Failed to get token", "details": res.text}

class SettingsRequest(BaseModel):
    allow_notifications: bool
    morning_window: bool
    afternoon_window: bool
    evening_window: bool
    delivery_method: str

@app.get("/flower/settings")
async def get_flower_settings(user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        settings = db.query(FlowerSettings).filter_by(user_id=user_id).first()
        if not settings:
            settings = FlowerSettings(id=f"settings-{user_id}", user_id=user_id)
            db.add(settings)
            db.commit()
        return {
            "allow_notifications": settings.allow_notifications,
            "morning_window": settings.morning_window,
            "afternoon_window": settings.afternoon_window,
            "evening_window": settings.evening_window,
            "delivery_method": settings.delivery_method
        }

@app.post("/flower/settings")
async def update_flower_settings(req: SettingsRequest, user_id: str = Depends(get_current_user)):
    with SessionLocal() as db:
        settings = db.query(FlowerSettings).filter_by(user_id=user_id).first()
        if not settings:
            settings = FlowerSettings(id=f"settings-{user_id}", user_id=user_id)
            db.add(settings)

        settings.allow_notifications = req.allow_notifications
        settings.morning_window = req.morning_window
        settings.afternoon_window = req.afternoon_window
        settings.evening_window = req.evening_window
        settings.delivery_method = req.delivery_method
        db.commit()
    return {"status": "success"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8080, reload=True)
