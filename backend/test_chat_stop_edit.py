"""
Tests for stopping a reply, regenerating it, and editing a sent message.

Stop: whether the client says it left (is_disconnected) or the request is
cancelled outright, the words already streamed are saved as a "stopped"
reply, and the graph's saved conversation is closed off: the cut-off answer
becomes the assistant's reply, and a tool call that never finished gets a
result, since providers refuse a tool call without one on the next turn.

Regenerate and edit: the saved messages and the graph's state are rewound
together to just before the chosen user message, matched by position,
and only inside the caller's own
chat. Asking again doesn't take the message's memories a second time.
"""
import asyncio
import os

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("AUTH_SECRET", "test-secret-for-chat-checks-0123456789")

from typing import Any, AsyncIterator, List, Optional

from fastapi.testclient import TestClient
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import database
from database import Base, ChatMessage, ChatSession, TokenUsage, UploadedFile
import main
import agent.turn as turn
from agent.auth import get_current_user

FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


WORDS = ["one ", "two ", "three ", "four ", "five ", "six "]


class SlowModel(BaseChatModel):
    """Streams WORDS one at a time, a little apart, so a turn can be cut off."""
    delay: float = 0.05

    @property
    def _llm_type(self) -> str:
        return "slow-fake"

    def _generate(self, messages, stop=None, run_manager=None, **kw) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="".join(WORDS)))])

    async def _astream(
        self, messages: List[BaseMessage], stop: Optional[List[str]] = None,
        run_manager: Optional[AsyncCallbackManagerForLLMRun] = None, **kw: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        for w in WORDS:
            await asyncio.sleep(self.delay)
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=w))
            if run_manager:
                await run_manager.on_llm_new_token(w, chunk=chunk)
            yield chunk


def build_graph(with_tool: bool = False):
    """agent -> END, or agent -> tools (slow) -> agent when with_tool."""
    model = SlowModel()

    async def agent(state: MessagesState):
        last = state["messages"][-1]
        if with_tool and last.type == "human":
            return {"messages": [AIMessage(content="", tool_calls=[
                {"id": "call-1", "name": "search", "args": {"q": "x"}},
            ])]}
        reply = None
        async for c in model.astream(state["messages"]):
            reply = c if reply is None else reply + c
        return {"messages": [AIMessage(content=reply.content)]}

    async def tools(state: MessagesState):
        await asyncio.sleep(5)  # never finishes inside a test
        return {"messages": []}

    g = StateGraph(MessagesState)
    g.add_node("agent", agent)
    g.add_edge(START, "agent")
    if with_tool:
        g.add_node("tools", tools)
        g.add_conditional_edges(
            "agent", lambda s: "tools" if getattr(s["messages"][-1], "tool_calls", None) else END,
        )
        g.add_edge("tools", "agent")
    else:
        g.add_edge("agent", END)
    return g.compile(checkpointer=InMemorySaver())


async def graph_messages(graph, thread_id):
    state = await graph.aget_state({"configurable": {"thread_id": thread_id}})
    return state.values.get("messages", [])


def saved(SessionLocal, thread_id):
    with SessionLocal() as db:
        return [
            (m.role, m.content, m.status)
            for m in db.query(ChatMessage)
            .filter(ChatMessage.session_id == thread_id)
            .order_by(ChatMessage.timestamp.asc())
        ]


async def collect(gen):
    """Drain a turn and return its events."""
    out = []
    async for e in gen:
        out.append(e)
    return out


async def turn_with_disconnect(graph, thread_id, message, after_chunks, **kw):
    texts = {"n": 0}

    async def gone():
        return texts["n"] >= after_chunks

    events = []
    async for e in turn.run_turn(
        graph, user_id="u1", message=message, thread_id=thread_id,
        model_key="inkling", is_disconnected=gone, **kw,
    ):
        events.append(e)
        if e["type"] == "text":
            texts["n"] += 1
    return events


async def main_async(SessionLocal):
    extracted = []

    async def fake_extract(message, user_id, thread_id=None):
        extracted.append(message)

    turn.extract_memories_background = fake_extract
    turn.MemoryStore.add_to_sensory_buffer = staticmethod(lambda *a, **k: None)

    print("\n1. A full reply")
    g = build_graph()
    events = await collect(turn.run_turn(g, user_id="u1", message="hi", thread_id="t-full", model_key="inkling"))
    text = "".join(e["text"] for e in events if e["type"] == "text")
    check("all words stream", text == "".join(WORDS))
    check("ends with done", events[-1]["type"] == "done")
    rows = saved(SessionLocal, "t-full")
    check("user and full reply saved, not marked stopped",
          rows == [("user", "hi", None), ("assistant", "".join(WORDS), None)])
    await asyncio.sleep(0.05)
    msgs = await graph_messages(g, "t-full")
    check("graph holds one question and one answer", [m.type for m in msgs] == ["human", "ai"])
    check("memories taken from the message", extracted == ["hi"])

    print("\n2. Stop: the client says it left")
    g = build_graph()
    events = await turn_with_disconnect(g, "t-stop", "tell me", after_chunks=2)
    check("no done event goes to a client that left", all(e["type"] != "done" for e in events))
    rows = saved(SessionLocal, "t-stop")
    check("the words already sent are saved", rows[-1][:2] == ("assistant", "one two "))
    check("the reply is marked stopped", rows[-1][2] == "stopped")
    await asyncio.sleep(0.1)
    msgs = await graph_messages(g, "t-stop")
    check("graph ends on the cut-off answer", [m.type for m in msgs] == ["human", "ai"] and msgs[-1].content == "one two ")
    events = await collect(turn.run_turn(g, user_id="u1", message="go on", thread_id="t-stop", model_key="inkling"))
    msgs = await graph_messages(g, "t-stop")
    check("the next turn follows on cleanly", [m.type for m in msgs] == ["human", "ai", "human", "ai"])

    print("\n3. Stop: the request is cancelled")
    g = build_graph()

    async def drain():
        async for _ in turn.run_turn(g, user_id="u1", message="long one", thread_id="t-cancel", model_key="inkling"):
            pass

    task = asyncio.create_task(drain())
    await asyncio.sleep(0.13)  # two or so words in
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    rows = saved(SessionLocal, "t-cancel")
    check("a cancelled reply is saved as stopped", rows[-1][0] == "assistant" and rows[-1][2] == "stopped")
    check("with the words that were streamed", 0 < len(rows[-1][1]) < len("".join(WORDS)))
    await asyncio.sleep(0.1)
    msgs = await graph_messages(g, "t-cancel")
    check("graph closed with the same text", msgs[-1].type == "ai" and msgs[-1].content == rows[-1][1])

    print("\n4. Stop before any word, inside a tool call")
    g = build_graph(with_tool=True)
    task = asyncio.create_task(collect(turn.run_turn(
        g, user_id="u1", message="search it", thread_id="t-tool", model_key="inkling")))
    await asyncio.sleep(0.2)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    await asyncio.sleep(0.1)
    msgs = await graph_messages(g, "t-tool")
    check("open tool call gets a result", [m.type for m in msgs] == ["human", "ai", "tool", "ai"])
    check("result is tied to the call", msgs[2].tool_call_id == "call-1" and msgs[2].content == turn.STOPPED_TOOL_RESULT)
    check("an empty stop leaves a placeholder answer", msgs[3].content == turn.STOPPED_PLACEHOLDER)
    rows = saved(SessionLocal, "t-tool")
    check("saved as an empty stopped reply", rows[-1] == ("assistant", "", "stopped"))

    print("\n4b. The next turn waits for a stop to settle")
    g = build_graph()
    real_close = turn.close_stopped_turn

    async def slow_close(*a):
        await asyncio.sleep(0.15)  # a slow database: the close-off lags behind
        await real_close(*a)

    turn.close_stopped_turn = slow_close
    await turn_with_disconnect(g, "t-race", "first", after_chunks=1)
    # No pause: the close-off is still pending when the next turn starts.
    await collect(turn.run_turn(g, user_id="u1", message="second", thread_id="t-race", model_key="inkling"))
    turn.close_stopped_turn = real_close
    msgs = await graph_messages(g, "t-race")
    check("stopped answer lands before the next question",
          [m.type for m in msgs] == ["human", "ai", "human", "ai"] and msgs[1].content == "one ")
    check("nothing left in flight", "t-race" not in turn._in_flight)

    print("\n5. Closing is a no-op when the turn already finished")
    g = build_graph()
    await collect(turn.run_turn(g, user_id="u1", message="hi", thread_id="t-done", model_key="inkling"))
    await turn.close_stopped_turn(g, "t-done", "late")
    msgs = await graph_messages(g, "t-done")
    check("no extra answer added", [m.type for m in msgs] == ["human", "ai"])

    print("\n6. Temporary chats stay unsaved, even when stopped")
    g = build_graph()
    await turn_with_disconnect(g, "t-temp", "secret", after_chunks=1, temporary=True)
    check("nothing saved", saved(SessionLocal, "t-temp") == [])

    print("\n7. Asking again doesn't take memories twice")
    extracted.clear()
    await collect(turn.run_turn(g, user_id="u1", message="again", thread_id="t-regen", model_key="inkling", regenerate=True))
    check("no extraction on regenerate", extracted == [])
    check("the message is still saved", saved(SessionLocal, "t-regen")[0] == ("user", "again", None))
    return g


def run():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(bind=engine, tables=[
        ChatMessage.__table__, ChatSession.__table__, TokenUsage.__table__, UploadedFile.__table__,
    ])
    SessionLocal = sessionmaker(bind=engine)
    database.SessionLocal = main.SessionLocal = turn.SessionLocal = SessionLocal

    asyncio.run(main_async(SessionLocal))

    print("\n8. Regenerate and edit endpoints")
    graph = build_graph()
    main.app.state.graph = graph
    current = {"user": "u1"}
    main.app.dependency_overrides[get_current_user] = lambda: current["user"]
    client = TestClient(main.app)

    async def three_turns():
        for q in ["first", "second", "third"]:
            await collect(turn.run_turn(graph, user_id="u1", message=q, thread_id="t-ep", model_key="inkling"))

    # InMemorySaver is a plain dict, so the endpoints (TestClient's loop) and
    # these turns (asyncio.run) can share it across event loops.
    asyncio.run(three_turns())

    r = client.post("/chat/regenerate", json={"thread_id": "t-ep"})
    check("regenerate returns the last question", r.status_code == 200 and r.json()["message"] == "third")
    check("its saved question and answer are gone",
          [c for _, c, _ in saved(SessionLocal, "t-ep")] == ["first", "".join(WORDS), "second", "".join(WORDS)])
    msgs = asyncio.run(graph_messages(graph, "t-ep"))
    check("graph rewound to match", [m.content for m in msgs if m.type == "human"] == ["first", "second"])

    r = client.post("/chat/edit", json={"thread_id": "t-ep", "user_index": 0})
    check("edit of the first message accepted", r.status_code == 200)
    check("everything from it on is gone", saved(SessionLocal, "t-ep") == [])
    msgs = asyncio.run(graph_messages(graph, "t-ep"))
    check("graph rewound to empty", msgs == [])

    r = client.post("/chat/regenerate", json={"thread_id": "t-ep"})
    check("nothing to regenerate in an empty chat: 400", r.status_code == 400)
    r = client.post("/chat/edit", json={"thread_id": "t-ep", "user_index": 3})
    check("editing a message that isn't there: 400", r.status_code == 400)

    asyncio.run(three_turns())
    current["user"] = "intruder"
    r = client.post("/chat/edit", json={"thread_id": "t-ep", "user_index": 0})
    check("someone else's chat: 404", r.status_code == 404)
    check("and nothing deleted", len(saved(SessionLocal, "t-ep")) == 6)
    current["user"] = "u1"

    # A stopped reply (or none at all) can still be asked again.
    with SessionLocal() as db:
        last = (db.query(ChatMessage).filter(ChatMessage.session_id == "t-ep")
                .order_by(ChatMessage.timestamp.desc()).first())
        db.delete(last)
        db.commit()
    r = client.post("/chat/regenerate", json={"thread_id": "t-ep"})
    check("regenerate works when the last question has no answer", r.status_code == 200 and r.json()["message"] == "third")

    r = client.get("/chats/t-ep")
    check("history includes each message's status", r.status_code == 200 and all("status" in m for m in r.json()))
    main.app.dependency_overrides.clear()

    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED")
        raise SystemExit(1)
    print("All chat stop/regenerate/edit checks passed.")


if __name__ == "__main__":
    run()
