"""
Whose data a piece of code may touch: the tenant context behind Postgres
row-level security.

A tenant is one user. Every request that signs someone in records their id
here (agent/auth.get_current_user, the MCP server, the WebSocket handshake);
every database transaction then tells Postgres who that is
(database._set_tenant), and the policies on tenant tables return and accept
only that user's rows. So a query that forgets `.filter(user_id == ...)`
gets nothing back instead of everyone's data, and an insert under the wrong
user_id fails.

Work that is genuinely for everyone runs as "system": the background loops
(reminder sweeps, calendar sync, decay), and operator scripts (reembed, evals).
They see all rows. Code with no context at all sees no tenant rows: the
default is closed.

Context variables follow asyncio tasks and asyncio.to_thread, so a task a
request starts (memory extraction, say) keeps its user. loop.run_in_executor
does not copy them; use asyncio.to_thread for anything that touches the
database.
"""

import asyncio
import contextvars
from contextlib import contextmanager
from typing import Optional

_user: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("ember_tenant_user", default=None)
_system: contextvars.ContextVar[bool] = contextvars.ContextVar("ember_tenant_system", default=False)


def current_user() -> Optional[str]:
    return _user.get()


def is_system() -> bool:
    return _system.get()


def set_user(user_id: Optional[str]) -> None:
    """For the rest of the current task (a request), act as this user."""
    _user.set(user_id or None)


def set_system() -> None:
    """For the rest of the current task or script, see every tenant's rows."""
    _system.set(True)


@contextmanager
def as_user(user_id: str):
    token = _user.set(user_id)
    try:
        yield
    finally:
        _user.reset(token)


@contextmanager
def as_system():
    token = _system.set(True)
    try:
        yield
    finally:
        _system.reset(token)


def system_task(coro) -> asyncio.Task:
    """Start a background loop as system, in a context of its own, so the flag
    can never leak into anything else."""
    ctx = contextvars.copy_context()
    ctx.run(_system.set, True)
    ctx.run(_user.set, None)
    return asyncio.get_running_loop().create_task(coro, context=ctx)


def user_task(user_id: str, coro) -> asyncio.Task:
    """Start work for one user, as that user and never as system, in a context
    of its own: for code that found the user while running as system (an
    unauthenticated webhook) and must not keep the system flag."""
    ctx = contextvars.copy_context()
    ctx.run(_system.set, False)
    ctx.run(_user.set, user_id)
    return asyncio.get_running_loop().create_task(coro, context=ctx)
