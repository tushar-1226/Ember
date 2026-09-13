"""
The WebSocket side of Ember Code: a turn where the tools run on the client.

The web UI can get away with SSE because everything flows one way — the server
runs the tools and narrates what it did. A terminal or editor can't: its whole
point is that read_file reads the user's actual file. That needs a round trip
mid-turn, which needs a duplex connection.

Shape of a connection:

    client                          server
    ------                          ------
    auth        ------------------>
                <------------------ ready (protocol, tool manifest)
    user_message ----------------->
                <------------------ text / tool_start / tool_end
                <------------------ tool_call        (run this, on your machine)
    tool_result ------------------>
                <------------------ text ...
                <------------------ memory_used
                <------------------ done

The receive loop and the turn run concurrently and must stay that way: the turn
blocks on a tool_result that only the receive loop can deliver. Running them in
sequence would deadlock on the first tool call.
"""

import asyncio
import os
import uuid
from typing import Any, Dict, Optional

from fastapi import WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from database import SessionLocal, ChatSession
from agent import client_tools

# A client tool call includes however long the user takes to approve it, so this
# is a backstop against a wedged client, not a performance bound. Anything
# shorter turns a coffee break into a failed turn.
TOOL_TIMEOUT = float(os.getenv("EMBER_CLIENT_TOOL_TIMEOUT", "600"))


class WebSocketToolBridge:
    """Executes tools on the connected client by frame exchange.

    Each call parks on a future keyed by call id; the receive loop resolves it
    when the matching tool_result arrives. Every exit path returns a string,
    because the model is going to read whatever comes back as the tool's output
    and an exception here would abort a turn the user could have recovered.
    """

    def __init__(self, session: "AgentSession"):
        self._session = session
        self._pending: Dict[str, asyncio.Future] = {}

    async def call(self, name: str, args: Dict[str, Any]) -> str:
        call_id = uuid.uuid4().hex[:12]
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[call_id] = future

        try:
            await self._session.send({
                "type": "tool_call", "id": call_id, "name": name, "input": args,
            })
        except Exception:
            self._pending.pop(call_id, None)
            return "Error: lost the connection to the client before the tool could run."

        try:
            return await asyncio.wait_for(future, timeout=TOOL_TIMEOUT)
        except asyncio.TimeoutError:
            return (
                f"Error: the client did not return a result for {name} within "
                f"{int(TOOL_TIMEOUT)}s. Do not retry it; tell the user what you were "
                "trying to do and stop."
            )
        finally:
            self._pending.pop(call_id, None)

    def resolve(self, call_id: str, output: str) -> None:
        future = self._pending.get(call_id)
        if future is not None and not future.done():
            future.set_result(output)

    def abandon_all(self, reason: str) -> None:
        for future in list(self._pending.values()):
            if not future.done():
                future.set_result(f"Error: {reason}")
        self._pending.clear()


def _owns_thread(thread_id: str, user_id: str) -> bool:
    """A thread that doesn't exist yet is fair game; one that exists isn't shared."""
    with SessionLocal() as db:
        session = db.query(ChatSession).filter(ChatSession.id == thread_id).first()
        return session is None or session.user_id == user_id


class AgentSession:
    """One authenticated WebSocket connection, serving one turn at a time."""

    def __init__(self, websocket: WebSocket, user_id: str, graph):
        self.ws = websocket
        self.user_id = user_id
        self.graph = graph
        self.bridge_id = f"ws-{uuid.uuid4().hex[:16]}"
        self.bridge = WebSocketToolBridge(self)
        self._send_lock = asyncio.Lock()
        self._turn: Optional[asyncio.Task] = None

    async def send(self, frame: dict) -> None:
        # The turn task and the receive loop both send; serialize them so two
        # frames can't interleave on the wire.
        async with self._send_lock:
            if self.ws.client_state == WebSocketState.CONNECTED:
                await self.ws.send_json(frame)

    async def serve(self) -> None:
        client_tools.register_bridge(self.bridge_id, self.bridge)
        await self.send({
            "type": "ready",
            "protocol": client_tools.PROTOCOL_VERSION,
            "user_id": self.user_id,
            "tools": client_tools.tool_manifest(),
        })
        try:
            while True:
                frame = await self.ws.receive_json()
                await self._dispatch(frame)
        except WebSocketDisconnect:
            pass
        except Exception as e:
            print(f"Agent WebSocket error: {e}")
        finally:
            await self._teardown()

    async def _dispatch(self, frame: dict) -> None:
        kind = frame.get("type")

        if kind == "ping":
            await self.send({"type": "pong"})

        elif kind == "tool_result":
            call_id = frame.get("id")
            if not call_id:
                return
            # A client that refuses or fails a tool still owes a result: the
            # model needs to read what happened and choose what to do next.
            if frame.get("error"):
                self.bridge.resolve(call_id, f"Error: {frame['error']}")
            else:
                self.bridge.resolve(call_id, str(frame.get("output", "")))

        elif kind == "cancel":
            await self._cancel_turn()

        elif kind == "user_message":
            await self._start_turn(frame)

        else:
            await self.send({"type": "error", "message": f"Unknown frame type: {kind!r}"})

    async def _start_turn(self, frame: dict) -> None:
        if self._turn is not None and not self._turn.done():
            await self.send({
                "type": "error",
                "message": "A turn is already running on this connection. Cancel it first.",
            })
            return

        thread_id = frame.get("thread_id") or f"cli-{uuid.uuid4().hex[:12]}"
        if not _owns_thread(thread_id, self.user_id):
            await self.send({"type": "error", "message": "Not found."})
            return

        self._turn = asyncio.create_task(self._run_turn(frame, thread_id))

    async def _run_turn(self, frame: dict, thread_id: str) -> None:
        from agent.turn import run_turn
        from agent.models import DEFAULT_MODEL_KEY

        as_of = frame.get("as_of")
        if as_of:
            from main import _parse_as_of
            as_of = _parse_as_of(as_of)

        try:
            async for event in run_turn(
                self.graph,
                user_id=self.user_id,
                message=frame.get("message", ""),
                thread_id=thread_id,
                model_key=frame.get("model_key") or DEFAULT_MODEL_KEY,
                temporary=bool(frame.get("temporary")),
                project_id=frame.get("project_id"),
                enable_web_search=frame.get("enable_web_search", True),
                as_of=as_of,
                tool_host="client",
                tool_bridge_id=self.bridge_id,
            ):
                event.setdefault("thread_id", thread_id)
                await self.send(event)
        except asyncio.CancelledError:
            self.bridge.abandon_all("the user interrupted this turn")
            await self.send({"type": "cancelled", "thread_id": thread_id})
            raise
        except Exception as e:
            print(f"Agent turn failed: {e}")
            await self.send({"type": "error", "message": "The turn failed. Try again."})
            await self.send({"type": "done", "thread_id": thread_id})

    async def _cancel_turn(self) -> None:
        if self._turn is None or self._turn.done():
            return
        self._turn.cancel()
        try:
            await self._turn
        except (asyncio.CancelledError, Exception):
            pass

    async def _teardown(self) -> None:
        client_tools.unregister_bridge(self.bridge_id)
        self.bridge.abandon_all("the client disconnected")
        await self._cancel_turn()
