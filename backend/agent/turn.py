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

If the client goes away mid-reply (the user pressed Stop, or closed the
tab), the turn keeps what was said so far: the partial reply is saved with
status "stopped", and the conversation state is closed off so the next turn
doesn't find a question with no answer, or tool calls with no results.
"""

from ids import new_id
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


def _prepare_session(
    *, thread_id: str, user_id: str, message: str, project_id: Optional[str], extract: bool = True,
) -> None:
    """Record the user's turn: sensory buffer, session row, message row.

    extract=False when the message is being asked again (regenerate): its
    memories were already taken the first time."""
    if extract:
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

        db.add(ChatMessage(id=new_id(), session_id=thread_id, role="user", content=message))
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
    tokens_in: float, tokens_out: float, status: Optional[str] = None,
) -> None:
    with SessionLocal() as db:
        db.add(ChatMessage(
            id=new_id(), session_id=thread_id, role="assistant",
            content=content, used_memory_ids=provenance, status=status,
        ))
        db.add(TokenUsage(
            id=new_id(), user_id=user_id, model_key=model_key,
            tokens_in=tokens_in, tokens_out=tokens_out,
        ))
        db.commit()


# Work still landing for a thread: a turn being saved, or a stopped turn being
# closed off in the graph. A new turn, a regenerate or an edit on that thread
# waits for it, so a late close-off can't land in the middle of the next turn.
_in_flight: dict[str, set] = {}


def _track(thread_id: str) -> asyncio.Future:
    fut = asyncio.get_running_loop().create_future()
    _in_flight.setdefault(thread_id, set()).add(fut)
    return fut


def _untrack(thread_id: str, fut: asyncio.Future) -> None:
    if not fut.done():
        fut.set_result(None)
    pending = _in_flight.get(thread_id)
    if pending is not None:
        pending.discard(fut)
        if not pending:
            _in_flight.pop(thread_id, None)


async def wait_until_settled(thread_id: str, timeout: float = 5.0) -> None:
    """Wait (bounded) for a thread's earlier turn to finish saving.

    Loops because a stopped turn hands over to its close-off task as it ends."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        pending = [f for f in _in_flight.get(thread_id, ()) if not f.done()]
        left = deadline - loop.time()
        if not pending or left <= 0:
            return
        await asyncio.wait(pending, timeout=left)


STOPPED_PLACEHOLDER = "(The user stopped this reply before it started.)"
STOPPED_TOOL_RESULT = "Stopped by the user before this tool finished."


async def close_stopped_turn(graph, thread_id: str, partial: str) -> None:
    """End a turn the user cut off, in the graph's saved conversation.

    The interrupted node never finished, so the checkpoint ends on the user's
    message, or on a tool call with no result. Providers reject a tool call
    without a result on the next turn, so answer each open call, then record
    what the assistant had said so far as its reply."""
    from langchain_core.messages import AIMessage, ToolMessage

    config = {"configurable": {"thread_id": thread_id}}
    state = await graph.aget_state(config)
    msgs = (state.values or {}).get("messages", []) if state else []
    last_human = max((i for i, m in enumerate(msgs) if m.type == "human"), default=-1)
    if last_human < 0:
        return
    tail = msgs[last_human + 1:]
    if any(m.type == "ai" and not getattr(m, "tool_calls", None) for m in tail):
        return  # the turn finished before the stop landed

    answered = {getattr(m, "tool_call_id", None) for m in tail if m.type == "tool"}
    closing = [
        ToolMessage(content=STOPPED_TOOL_RESULT, tool_call_id=call["id"])
        for m in tail if m.type == "ai"
        for call in (getattr(m, "tool_calls", None) or [])
        if call.get("id") and call["id"] not in answered
    ]
    closing.append(AIMessage(content=partial or STOPPED_PLACEHOLDER))
    await graph.aupdate_state(config, {"messages": closing}, as_node="agent")


def _close_in_background(graph, thread_id: str, partial: str) -> None:
    # Called while the turn itself is being cancelled, so it can't await;
    # a fresh task isn't caught up in that cancellation.
    try:
        fut = _track(thread_id)
    except RuntimeError:
        return

    async def _run():
        try:
            await close_stopped_turn(graph, thread_id, partial)
        except Exception as e:
            print(f"Could not close stopped turn {thread_id}: {e}")
        finally:
            _untrack(thread_id, fut)

    asyncio.get_running_loop().create_task(_run())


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
    regenerate: bool = False,
    channel: Optional[str] = None,
) -> AsyncIterator[dict[str, Any]]:
    from agent.models import get_model
    from agent.graph import generate_image

    config = {"configurable": {
        "thread_id": thread_id,
        "model_key": model_key,
        "enable_web_search": enable_web_search,
        "user_id": user_id,
        "as_of": as_of,
        "temporary": temporary,
        "tool_host": tool_host,
        "tool_bridge_id": tool_bridge_id,
        # "whatsapp": a narrower tool set and prompt (agent/graph.py, agent/whatsapp.py)
        "channel": channel,
    }}

    if tool_host == "server":
        # Point the sandboxed file/shell tools at this session's workspace.
        # In client mode there is no server-side workspace to point at.
        from agent.coding_tools import set_workspace
        set_workspace(thread_id)

    # A stopped turn on this thread may still be closing itself off.
    await wait_until_settled(thread_id)

    # Temporary chats leave no trace: no sensory buffer, no memory extraction,
    # no persisted session/messages.
    if not temporary:
        _prepare_session(
            thread_id=thread_id, user_id=user_id, message=message,
            project_id=project_id, extract=not regenerate,
        )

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

    # False until the reply is saved one way or another; if the turn ends
    # without that (stopped, disconnected, cancelled), `finally` saves it.
    finished = False
    settled = _track(thread_id)
    try:
        async for event in graph.astream_events(
            {"messages": [("user", message_with_context)]}, config, version="v2"
        ):
            if is_disconnected is not None and await is_disconnected():
                return  # the finally below keeps the partial reply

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

            elif kind == "on_chain_end" and event.get("name") == "agent":
                # call_model attaches the fallback note and the memories it
                # used after the model call returns, which is after
                # on_chat_model_end was read; the node's own end event always
                # comes later and carries them.
                out = (event.get("data") or {}).get("output") or {}
                msgs = out.get("messages") if isinstance(out, dict) else None
                meta = (getattr(msgs[-1], "response_metadata", None) or {}) if msgs else {}
                if meta.get("used_memories") and not used_memories:
                    used_memories = meta["used_memories"]
                if meta.get("model_fallback") and fallback is None:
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

        # Save before the last yields: a client that leaves right now would
        # otherwise turn a complete reply into a "stopped" one.
        if not temporary:
            _persist_reply(
                thread_id=thread_id, user_id=user_id, content=assistant_content,
                provenance=provenance, model_key=(fallback or {}).get("used", model_key),
                tokens_in=tokens_in, tokens_out=tokens_out,
            )
        finished = True

        if provenance:
            yield {"type": "memory_used", "memories": provenance}

        yield {"type": "done", "tokens_in": int(tokens_in), "tokens_out": int(tokens_out)}

    except Exception:
        finished = True
        import traceback
        # Log the full traceback server-side only — never stream internals
        # (file paths, library versions, stack frames) to the client.
        print(f"Chat stream error: {traceback.format_exc()}")
        if not temporary:
            with SessionLocal() as db:
                db.add(ChatMessage(
                    id=new_id(), session_id=thread_id,
                    role="assistant", content=GENERIC_ERROR,
                ))
                db.commit()
        yield {"type": "error", "message": GENERIC_ERROR}
        yield {"type": "done"}

    finally:
        if not finished:
            # Stopped: keep what was said, marked so the UI can show it.
            if not temporary:
                try:
                    _persist_reply(
                        thread_id=thread_id, user_id=user_id, content=assistant_content,
                        provenance=None, model_key=(fallback or {}).get("used", model_key),
                        tokens_in=tokens_in, tokens_out=tokens_out, status="stopped",
                    )
                except Exception as e:
                    print(f"Could not save stopped reply in {thread_id}: {e}")
            _close_in_background(graph, thread_id, assistant_content)
        _untrack(thread_id, settled)
