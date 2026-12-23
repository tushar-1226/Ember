"""
One conversational turn, independent of how it's delivered.

Ember now speaks to two kinds of client. The web UI streams over SSE
(POST /chat/stream); a terminal or editor streams over a WebSocket
(/agent/ws) because it also has to send tool calls back the other way.
Both want identical behaviour out of a turn: the same memory writes, the
same persistence, the same provenance, the same token accounting.

So the turn lives here and yields transport-neutral events, and each
endpoint is a thin adapter over it. Two copies of this logic would have
drifted within a week.

Events yielded (each a dict with a "type"):
    tool_start   name, input    a server-side tool began (display only)
    tool_end     name           that tool finished
    text         text           a chunk of the assistant's reply
    memory_used  memories       what the reply drew on, as a fixed snapshot
    model_fallback requested, used, requested_label, used_label
                                the picked model didn't answer; another did
    done         tokens_in, tokens_out
    error        message        user-safe; details are logged server-side
"""

import asyncio
import json
import uuid
from datetime import datetime
from typing import Any, AsyncIterator, Awaitable, Callable, Optional

from database import SessionLocal, ChatSession, ChatMessage, TokenUsage, UploadedFile
from agent.memory import MemoryStore
from agent.extractor import extract_memories_background
from agent import client_tools

GENERIC_ERROR = (
    "The AI model is currently degraded or unreachable. "
    "Please select a different model or try again."
)


def _prepare_session(*, thread_id: str, user_id: str, message: str, project_id: Optional[str]) -> None:
    """Record the user's turn: sensory buffer, session row, message row."""
    MemoryStore.add_to_sensory_buffer(thread_id, {"role": "user", "message": message})

    async def _safe_extract():
        try:
            await extract_memories_background(message, user_id, thread_id=thread_id)
        except Exception as e:
            print(f"Background memory extraction failed: {e}")

    asyncio.create_task(_safe_extract())

    with SessionLocal() as db:
        session = db.query(ChatSession).filter(ChatSession.id == thread_id).first()
        if not session:
            title = message[:30] + ("..." if len(message) > 30 else "")
            session = ChatSession(id=thread_id, user_id=user_id, title=title, project_id=project_id)
            db.add(session)
        else:
            session.updated_at = datetime.utcnow()

        db.add(ChatMessage(id=str(uuid.uuid4()), session_id=thread_id, role="user", content=message))
        db.commit()


def _document_context(thread_id: str, message: str) -> str:
    """Relevant chunks from this session's uploads, retrieved rather than injected wholesale."""
    with SessionLocal() as db:
        has_files = db.query(UploadedFile).filter(UploadedFile.session_id == thread_id).first()
    if not has_files:
        return ""
    chunks = MemoryStore.search_document_chunks(message, thread_id, top_k=5)
    if not chunks:
        return ""
    body = "".join(f"\n{c['text']}\n" for c in chunks)
    return f"\n\n--- RELEVANT DOCUMENT CONTEXT ---\n{body}--- END DOCUMENT CONTEXT ---\n\n"


def _persist_reply(
    *, thread_id: str, user_id: str, content: str, provenance, model_key: str,
    tokens_in: float, tokens_out: float,
) -> None:
    with SessionLocal() as db:
        db.add(ChatMessage(
            id=str(uuid.uuid4()), session_id=thread_id, role="assistant",
            content=content, used_memory_ids=provenance,
        ))
        db.add(TokenUsage(
            id=str(uuid.uuid4()), user_id=user_id, model_key=model_key,
            tokens_in=tokens_in, tokens_out=tokens_out,
        ))
        db.commit()


async def run_turn(
    graph,
    *,
    user_id: str,
    message: str,
    thread_id: str,
    model_key: str,
    temporary: bool = False,
    project_id: Optional[str] = None,
    enable_web_search: bool = True,
    as_of: Optional[datetime] = None,
    tool_host: str = "server",
    tool_bridge_id: Optional[str] = None,
    is_disconnected: Optional[Callable[[], Awaitable[bool]]] = None,
) -> AsyncIterator[dict[str, Any]]:
    from agent.models import get_model
    from agent.graph import generate_image

    config = {"configurable": {
        "thread_id": thread_id,
        "model_key": model_key,
        "enable_web_search": enable_web_search,
        "user_id": user_id,
        "as_of": as_of,
        "tool_host": tool_host,
        "tool_bridge_id": tool_bridge_id,
    }}

    if tool_host == "server":
        # Point the sandboxed file/shell tools at this session's workspace.
        # In client mode there is no server-side workspace to point at.
        from agent.coding_tools import set_workspace
        set_workspace(thread_id)

    # Temporary chats leave no trace: no sensory buffer, no memory extraction,
    # no persisted session/messages.
    if not temporary:
        _prepare_session(thread_id=thread_id, user_id=user_id, message=message, project_id=project_id)

    tokens_in = len(message.split()) * 1.3
    tokens_out = 0.0
    assistant_content = ""
    used_memories: list = []
    fallback: Optional[dict] = None

    # An image model can't hold a conversation — route the prompt straight to
    # image generation and stream back the resulting markdown.
    if get_model(model_key).get("kind") == "image":
        prompt = message.strip() or "a single ember glowing in the dark"
        yield {"type": "tool_start", "name": "generate_image", "input": None}
        img_md = await asyncio.to_thread(generate_image, prompt)
        yield {"type": "tool_end", "name": "generate_image"}
        yield {"type": "text", "text": img_md}
        yield {"type": "done", "tokens_in": int(tokens_in), "tokens_out": 0}
        if not temporary:
            _persist_reply(
                thread_id=thread_id, user_id=user_id, content=img_md, provenance=None,
                model_key=model_key, tokens_in=tokens_in, tokens_out=0,
            )
        return

    file_context = _document_context(thread_id, message)
    if file_context:
        question = message if message.strip() else "Please summarize this document."
        message_with_context = file_context + "User question: " + question
    else:
        message_with_context = message if message.strip() else "Hello!"

    # In client mode the client is executing these itself and already knows
    # when they start and finish; echoing them back would double-render.
    suppress = client_tools.TOOL_NAMES if tool_host == "client" else frozenset()

    try:
        async for event in graph.astream_events(
            {"messages": [("user", message_with_context)]}, config, version="v2"
        ):
            if is_disconnected is not None and await is_disconnected():
                break

            kind = event["event"]

            if kind == "on_tool_start":
                if event["name"] in suppress:
                    continue
                # Include the tool input so the UI can show the target
                # (which file was read/edited, which command ran).
                yield {"type": "tool_start", "name": event["name"], "input": event["data"].get("input")}

            elif kind == "on_tool_end":
                if event["name"] in suppress:
                    continue
                yield {"type": "tool_end", "name": event["name"]}

            elif kind == "on_chain_end" and event.get("name") == "agent" and fallback is None:
                # call_model attaches the fallback note after the model call
                # returns, which can be after on_chat_model_end was read; the
                # node's own end event always comes later.
                out = (event.get("data") or {}).get("output") or {}
                msgs = out.get("messages") if isinstance(out, dict) else None
                meta = (getattr(msgs[-1], "response_metadata", None) or {}) if msgs else {}
                if meta.get("model_fallback"):
                    fallback = meta["model_fallback"]
                    yield {"type": "model_fallback", **fallback}

            elif kind == "on_chat_model_stream":
                chunk = event["data"]["chunk"]
                content_str = chunk.content if isinstance(chunk.content, str) else str(chunk.content)
                if content_str and content_str != "[]":
                    assistant_content += content_str
                    tokens_out += len(content_str.split()) * 1.3
                    yield {"type": "text", "text": content_str}

            elif kind == "on_chat_model_end":
                output = event["data"]["output"]
                if getattr(output, "usage_metadata", None):
                    um = output.usage_metadata
                    tokens_in = um.get("input_tokens", tokens_in)
                    tokens_out = um.get("output_tokens", tokens_out)
                # Which memories the agent drew on — attached by call_model.
                meta = getattr(output, "response_metadata", None) or {}
                if meta.get("used_memories"):
                    used_memories = meta["used_memories"]
                if meta.get("model_fallback") and fallback is None:
                    fallback = meta["model_fallback"]
                    yield {"type": "model_fallback", **fallback}
                # If nothing streamed, send the final output.
                if not assistant_content and output.content:
                    content_str = output.content if isinstance(output.content, str) else str(output.content)
                    if content_str and content_str != "[]":
                        assistant_content = content_str
                        yield {"type": "text", "text": content_str}

        # Trimmed, JSON-safe provenance snapshot — a fixed record of what was
        # true when this reply was generated, not a live pointer, so it stays
        # accurate even if the underlying memory later changes or is forgotten.
        #
        # NOTE: `id` here must be the *source memory* id (semantic_facts /
        # procedural_workflows), not `m["id"]` — that one is the
        # memory_embeddings row id, which nothing else in the app can resolve,
        # so chips built from it can't link back to anything.
        provenance = [
            {
                "id": m["memory_id"],
                "memory_type": m["memory_type"],
                "content": m["content"],
                "timestamp": m.get("timestamp"),
                "session_id": m.get("session_id"),
            }
            for m in used_memories
        ] if used_memories else None

        if provenance:
            yield {"type": "memory_used", "memories": provenance}

        yield {"type": "done", "tokens_in": int(tokens_in), "tokens_out": int(tokens_out)}

        if not temporary:
            _persist_reply(
                thread_id=thread_id, user_id=user_id, content=assistant_content,
                provenance=provenance, model_key=(fallback or {}).get("used", model_key),
                tokens_in=tokens_in, tokens_out=tokens_out,
            )

    except Exception:
        import traceback
        # Log the full traceback server-side only — never stream internals
        # (file paths, library versions, stack frames) to the client.
        print(f"Chat stream error: {traceback.format_exc()}")
        if not temporary:
            with SessionLocal() as db:
                db.add(ChatMessage(
                    id=str(uuid.uuid4()), session_id=thread_id,
                    role="assistant", content=GENERIC_ERROR,
                ))
                db.commit()
        yield {"type": "error", "message": GENERIC_ERROR}
        yield {"type": "done"}
