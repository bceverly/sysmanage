# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Who holds the database connections (ROADMAP 28.20).

Production, 2026-12-05: a minute after a restart, a tenant's pool (5 + 10
overflow) stayed full for about 30 s and four manual scans got ``QueuePool
limit ... reached`` -- and the log could not say what held the 15
connections.  Raising the pool would only hide it.

Every pool (the bootstrap one, the registry's, and each tenant's, which the
licensed multi-tenancy engine creates) now notes where each connection was
checked out.  Two things come of it:

* a connection given back after more than ``database_pool.hold_warning_seconds``
  (default 10) is logged with the code that took it -- once per call site per
  ten minutes, so a slow path names itself without flooding the log;
* when a request times out waiting for a connection, :func:`log_holders`
  lists who holds that pool's connections and for how long.

The cost is one short stack walk per checkout.
"""

from __future__ import annotations

import asyncio
import contextvars
import os
import sys
import threading
import time
from typing import Dict, List, Optional, Tuple

from sqlalchemy import event
from sqlalchemy.pool import Pool

from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.persistence.pool_watch")

DEFAULT_HOLD_WARNING_SECONDS = 10.0
WARN_EVERY_SECONDS = 600.0
FULL_EVERY_SECONDS = 60.0
_FRAMES = 4  # SysManage frames kept per call site
_BACKEND = os.sep + "backend" + os.sep
_SKIP = (os.sep + "persistence" + os.sep, "pool_watch")

_lock = threading.Lock()
# id(connection record) -> (pool id, checked out at, call site)
_held: Dict[int, Tuple[int, float, str]] = {}
_warned: Dict[str, float] = {}
_clock = time.monotonic  # replaceable in tests
# The request being served ("GET /api/v1/..."), set by RequestLabel: the
# licensed engines are compiled, so their own code leaves no frames to name.
_request: contextvars.ContextVar = contextvars.ContextVar(
    "pool_watch_request", default=None
)
_ENTRY = (os.sep + "backend" + os.sep + "main.py",)  # the process's own start
_settings = {"hold_warning": DEFAULT_HOLD_WARNING_SECONDS, "installed": False}


def _call_site() -> str:
    """The innermost SysManage frames that asked for the connection."""
    sites: List[str] = []
    frame = sys._getframe(2)  # pylint: disable=protected-access
    while frame is not None and len(sites) < _FRAMES:
        name = frame.f_code.co_filename
        if (
            _BACKEND in name
            and not any(skip in name for skip in _SKIP)
            and not name.endswith(_ENTRY)
        ):
            short = name[name.rfind(_BACKEND) + 1 :]
            sites.append(f"{short}:{frame.f_lineno} {frame.f_code.co_name}")
        frame = frame.f_back
    where = " <- ".join(sites) or "(outside SysManage code)"
    context = _request.get() or _task()
    return f"{where} [{context}]" if context else where


def _task() -> Optional[str]:
    """The asyncio task asking, when on the event loop: its coroutine names a
    compiled engine's background loop when no frame can."""
    try:
        task = asyncio.current_task()
    except RuntimeError:  # not on an event loop (a worker thread)
        return None
    if task is None:
        return None
    coro = task.get_coro()
    name = getattr(coro, "__qualname__", None) or type(coro).__name__
    module = getattr(getattr(coro, "cr_code", None), "co_filename", None)
    return f"task {name}" + (f" in {os.path.basename(module)}" if module else "")


def _database(dbapi) -> str:
    """The database a connection is to (psycopg), so a tenant's pool is told
    from the bootstrap one."""
    info = getattr(dbapi, "info", None)
    return getattr(info, "dbname", None) or "?"


def _on_checkout(dbapi, record, proxy) -> None:
    pool = getattr(proxy, "_pool", None)
    site = f"{_call_site()} on {_database(dbapi)}"
    with _lock:
        _held[id(record)] = (id(pool), _clock(), site)
    if _full(pool):
        _log_full(pool, _database(dbapi))


def _full(pool) -> bool:
    """This checkout took the pool's last connection (size + overflow)."""
    try:
        limit = pool.size() + pool._max_overflow  # pylint: disable=protected-access
        return (
            pool._max_overflow >= 0 and pool.checkedout() >= limit
        )  # pylint: disable=protected-access
    except (AttributeError, TypeError):  # not a QueuePool
        return False


def _log_full(pool, database: str) -> None:
    """The pool has no connection left: who holds them (once a minute per
    pool), before any request has waited ``timeout`` for one."""
    now = _clock()
    key = f"full:{id(pool)}"
    with _lock:
        if now - _warned.get(key, -FULL_EVERY_SECONDS) < FULL_EVERY_SECONDS:
            return
        _warned[key] = now
    rows = holders(pool)
    lines = "\n".join(f"  {held:7.1f} s  {site}" for held, site in rows)
    logger.warning(
        "Every connection to %s is in use (%d); held by:\n%s",
        database,
        len(rows),
        lines,
    )


class RequestLabel:  # pylint: disable=too-few-public-methods
    """ASGI middleware: labels a request's connections with its method and
    path (a route the licensed engines serve shows no SysManage frame)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        label = f"{scope.get('method') or 'WS'} {scope.get('path')}"
        token = _request.set(label)
        http = scope["type"] == "http"
        if http:
            _in_flight[0] += 1  # the event loop is single-threaded
        try:
            await self.app(scope, receive, send)
        finally:
            if http:
                _in_flight[0] -= 1
            _request.reset(token)


# HTTP requests this worker is answering now (engine_recycle waits for a
# quiet moment before replacing the worker).
_in_flight = [0]


def http_in_flight() -> int:
    """How many HTTP requests this worker is answering right now."""
    return _in_flight[0]


def _on_checkin(_dbapi, record) -> None:
    with _lock:
        entry = _held.pop(id(record), None)
    if entry is None:
        return
    held = _clock() - entry[1]
    if held < _settings["hold_warning"]:
        return
    now = _clock()
    with _lock:
        if now - _warned.get(entry[2], -WARN_EVERY_SECONDS) < WARN_EVERY_SECONDS:
            return
        _warned[entry[2]] = now
    logger.warning("A database connection was held for %.1f s by %s", held, entry[2])


def long_lived(connection) -> None:
    """Stop watching ``connection`` (a SQLAlchemy Connection) for this
    checkout: it is held on purpose for the process's life (the leadership
    advisory locks), so its hold is neither slow nor a holder to blame."""
    try:
        record = (
            connection.connection._connection_record
        )  # pylint: disable=protected-access
    except AttributeError:
        return
    with _lock:
        _held.pop(id(record), None)


def holders(pool: Optional[Pool] = None, limit: int = 20) -> List[Tuple[float, str]]:
    """``(seconds held, call site)`` for connections checked out now, longest
    first; only ``pool``'s when given."""
    now = _clock()
    with _lock:
        rows = [
            (now - since, site)
            for pool_id, since, site in _held.values()
            if pool is None or pool_id == id(pool)
        ]
    return sorted(rows, reverse=True)[:limit]


def log_holders(reason: str) -> None:
    """Log who holds connections right now (on a pool timeout)."""
    rows = holders()
    if not rows:
        logger.warning("%s; no connection is checked out in this worker", reason)
        return
    lines = "\n".join(f"  {held:7.1f} s  {site}" for held, site in rows)
    logger.warning("%s; connections held in this worker:\n%s", reason, lines)


def install(app_config: Optional[dict] = None) -> None:
    """Watch every pool (idempotent).  ``hold_warning_seconds`` <= 0 turns
    the slow-hold warning off; the holders list on a timeout stays."""
    raw = ((app_config or {}).get("database_pool") or {}).get("hold_warning_seconds")
    try:
        warn = float(raw) if raw is not None else DEFAULT_HOLD_WARNING_SECONDS
    except (TypeError, ValueError):
        warn = DEFAULT_HOLD_WARNING_SECONDS
    _settings["hold_warning"] = warn if warn > 0 else float("inf")
    if _settings["installed"]:
        return
    event.listen(Pool, "checkout", _on_checkout)
    event.listen(Pool, "checkin", _on_checkin)
    _settings["installed"] = True
