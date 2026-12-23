"""
Tests for /agent/ws — the duplex channel that lets Ember's coding tools run on
the user's machine instead of in the server-side sandbox.

The model is stubbed out. What's under test is the transport a CLI or editor
will break against: the auth handshake, the tool_call/tool_result round trip,
cancellation, and the guards around them. Thread ownership is checked against a
real (sqlite) database, because it's the one thing here that keeps one user's
session out of another's terminal.
"""
import os
import time

os.environ.setdefault("POSTGRES_URL", "postgresql://unused/unused")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("AUTH_SECRET", "test-secret-for-agent-ws")

import jwt
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import database
from database import Base, ChatSession
import main
from agent import client_tools, ws_session
import agent.turn as turn_module

USER = "user-under-test"
FAILURES = []


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        FAILURES.append(label)


def install_db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine, tables=[ChatSession.__table__])
    SessionLocal = sessionmaker(bind=engine)
    for mod in (database, main, ws_session):
        mod.SessionLocal = SessionLocal
    return SessionLocal


def token(user_id=USER):
    # Shaped like the frontend's session token, which always carries an expiry.
    return jwt.encode({"sub": user_id, "exp": int(time.time()) + 3600}, os.environ["AUTH_SECRET"], algorithm="HS256")


def handshake(ws, protocol=client_tools.PROTOCOL_VERSION):
    ws.send_json({"type": "auth", "token": token(), "protocol": protocol})
    return ws.receive_json()


def closes_with(client, code, send):
    """Run `send` against a fresh connection; return the close code we got."""
    try:
        with client.websocket_connect("/agent/ws") as ws:
            send(ws)
            ws.receive_json()
    except WebSocketDisconnect as e:
        return e.code == code
    return False


def stub_turn(tool_name, tool_args, prefix="done"):
    """A turn that calls exactly one client tool and reports what came back."""
    async def fake_run_turn(graph, *, tool_bridge_id, tool_host, **kw):
        assert tool_host == "client"
        bridge = client_tools.get_bridge(tool_bridge_id)
        assert bridge is not None, "the connection should have registered a bridge"
        output = await bridge.call(tool_name, tool_args)
        yield {"type": "text", "text": f"{prefix}:{output}"}
        yield {"type": "done", "tokens_in": 1, "tokens_out": 2}
    turn_module.run_turn = fake_run_turn


def main_test():
    SessionLocal = install_db()
    # The endpoint reads the compiled graph off app.state; the stubbed turn
    # never touches it, but it has to be there.
    main.app.state.graph = object()
    client = TestClient(main.app)

    # ------------------------------------------------------------------
    print("\n1. The contract is published before anyone connects")
    body = client.get("/agent/tools").json()
    check("the manifest declares a protocol version",
          body["protocol"] == client_tools.PROTOCOL_VERSION)
    check("it lists every client-executed tool",
          {t["name"] for t in body["tools"]} == client_tools.TOOL_NAMES)
    check("every tool ships an argument schema a client can implement against",
          all(t["parameters"]["type"] == "object" for t in body["tools"]))
    check("schemas stay flat — no nested objects for the model to get wrong",
          all(p.get("type") != "object"
              for t in body["tools"] for p in t["parameters"]["properties"].values()))
    check("tools that change things are marked for approval",
          {t["name"] for t in body["tools"] if t["mutates"]}
          == {"write_file", "edit_file", "run_command"})

    # ------------------------------------------------------------------
    print("\n2. Nothing runs before the connection is authenticated")
    check("a first frame that isn't auth is refused",
          closes_with(client, 4401, lambda ws: ws.send_json({"type": "user_message", "message": "hi"})))
    check("a token that doesn't verify is refused",
          closes_with(client, 4401, lambda ws: ws.send_json({"type": "auth", "token": "not-a-jwt"})))
    check("a client speaking a different protocol is refused at the handshake",
          closes_with(client, 4426, lambda ws: ws.send_json(
              {"type": "auth", "token": token(), "protocol": client_tools.PROTOCOL_VERSION + 99})))

    with client.websocket_connect("/agent/ws") as ws:
        ready = handshake(ws)
        check("a good handshake answers with ready", ready["type"] == "ready")
        check("ready identifies the user", ready["user_id"] == USER)
        check("ready carries the tool contract",
              {t["name"] for t in ready["tools"]} == client_tools.TOOL_NAMES)

    # ------------------------------------------------------------------
    print("\n3. A tool call goes out to the client and its result comes back")
    stub_turn("read_file", {"path": "README.md"})
    with client.websocket_connect("/agent/ws") as ws:
        handshake(ws)
        ws.send_json({"type": "user_message", "message": "read the readme", "thread_id": "t1"})
        call = ws.receive_json()
        check("the server asks the client to run the tool", call["type"] == "tool_call")
        check("it says which tool", call["name"] == "read_file")
        check("it passes the arguments through", call["input"] == {"path": "README.md"})
        check("the call is addressable", bool(call.get("id")))

        ws.send_json({"type": "tool_result", "id": call["id"], "output": "# Ember"})
        text = ws.receive_json()
        check("the result reaches the turn", text["text"] == "done:# Ember")
        check("events are tagged with their thread", text["thread_id"] == "t1")
        check("the turn completes", ws.receive_json()["type"] == "done")

    # ------------------------------------------------------------------
    print("\n4. A tool the client won't or can't run is an answer, not a crash")
    # The model has to be able to read what went wrong and choose differently.
    # Killing the turn instead would strand the user mid-task.
    stub_turn("run_command", {"command": "rm -rf /"})
    with client.websocket_connect("/agent/ws") as ws:
        handshake(ws)
        ws.send_json({"type": "user_message", "message": "clean up", "thread_id": "t1"})
        call = ws.receive_json()
        ws.send_json({"type": "tool_result", "id": call["id"], "error": "user declined"})
        check("a refusal comes back to the model as tool output",
              ws.receive_json()["text"] == "done:Error: user declined")

    stub_turn("list_dir", {"path": "."})
    with client.websocket_connect("/agent/ws") as ws:
        handshake(ws)
        ws.send_json({"type": "user_message", "message": "look around", "thread_id": "t1"})
        call = ws.receive_json()
        ws.send_json({"type": "tool_result", "id": "no-such-call", "output": "ignored"})
        ws.send_json({"type": "tool_result", "id": call["id"], "output": "src/"})
        check("a result nobody is waiting on is ignored, not fatal",
              ws.receive_json()["text"] == "done:src/")

    # ------------------------------------------------------------------
    print("\n5. One turn at a time, on a thread you own")
    stub_turn("list_dir", {"path": "."})
    with client.websocket_connect("/agent/ws") as ws:
        handshake(ws)
        ws.send_json({"type": "user_message", "message": "one", "thread_id": "t1"})
        call = ws.receive_json()
        ws.send_json({"type": "user_message", "message": "two", "thread_id": "t1"})
        err = ws.receive_json()
        check("a second turn on a busy connection is rejected",
              err["type"] == "error" and "already running" in err["message"])
        ws.send_json({"type": "tool_result", "id": call["id"], "output": "src/"})
        check("and the first turn is unharmed", ws.receive_json()["type"] == "text")

    with SessionLocal() as db:
        db.add(ChatSession(id="theirs", user_id="someone-else", title="not yours"))
        db.commit()
    with client.websocket_connect("/agent/ws") as ws:
        handshake(ws)
        ws.send_json({"type": "user_message", "message": "hi", "thread_id": "theirs"})
        check("another user's thread can't be resumed from a terminal",
              ws.receive_json() == {"type": "error", "message": "Not found."})

    # ------------------------------------------------------------------
    print("\n6. The user can interrupt, and the connection survives it")
    async def never_answered(graph, *, tool_bridge_id, **kw):
        bridge = client_tools.get_bridge(tool_bridge_id)
        await bridge.call("run_command", {"command": "sleep 999"})
        yield {"type": "done"}
    turn_module.run_turn = never_answered

    with client.websocket_connect("/agent/ws") as ws:
        handshake(ws)
        ws.send_json({"type": "user_message", "message": "wait forever", "thread_id": "t1"})
        check("the turn parks on the tool call", ws.receive_json()["type"] == "tool_call")
        ws.send_json({"type": "cancel"})
        check("cancel unsticks it", ws.receive_json()["type"] == "cancelled")
        ws.send_json({"type": "ping"})
        check("the connection is still usable afterwards", ws.receive_json() == {"type": "pong"})

    with client.websocket_connect("/agent/ws") as ws:
        handshake(ws)
        ws.send_json({"type": "nonsense"})
        check("an unknown frame is reported", ws.receive_json()["type"] == "error")
        ws.send_json({"type": "ping"})
        check("and doesn't kill the connection", ws.receive_json() == {"type": "pong"})

    # ------------------------------------------------------------------
    print("\n7. A dropped client doesn't leak")
    stub_turn("list_dir", {"path": "."})
    with client.websocket_connect("/agent/ws") as ws:
        handshake(ws)
        ws.send_json({"type": "user_message", "message": "hi", "thread_id": "t1"})
        ws.receive_json()
        check("a live connection has a registered bridge", len(client_tools._BRIDGES) == 1)

    # A leaked bridge pins a dead connection for the life of the process.
    for _ in range(100):
        if not client_tools._BRIDGES:
            break
        time.sleep(0.02)
    check("disconnecting unregisters it", client_tools._BRIDGES == {})

    print()
    if FAILURES:
        print(f"{len(FAILURES)} FAILED: {FAILURES}")
        raise SystemExit(1)
    print("All agent WebSocket checks passed.")


if __name__ == "__main__":
    main_test()
