# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The rate-based hold of four-eyes for fleet-wide power (ROADMAP 28.5,
Bryan's decision 2026-12-18).

A bulk request is held as a whole when it is aimed at more hosts than the
tenant's threshold (``fleet_four_eyes``).  An API client -- or a person --
looping over a per-host route never sent such a request, so while the
tenant's setting is on this counts, per person or API key, the distinct hosts
sent a command through per-host routes in a sliding window (the tenant's
``window``, default 10 minutes).  The request that would take the count past
the threshold, and every one after it in the window, is held for a second
approver like a bulk request (kind ``host_command``), not refused.

How it sees a per-host command: every outbound command goes through
``QueueOperations.enqueue_message``, which calls ``on_command``.  Inside an
HTTP request (``FleetRateMiddleware`` binds who asked and the request itself)
that is a command a person or key caused.  A request four-eyes already judged
as a whole (a bulk route calling ``fleet_four_eyes.hold``) is not counted, nor
is an approved request being performed, nor the reads the agent classes as
reads (refreshing inventory and the like: they change nothing).

The count lives in the database (``fleet_command_ledger``), so every server
worker sees the same one.  Holding raises ``RateHeld`` -- a BaseException, so
a route's ``except Exception`` cannot swallow it -- before the command is
queued; the route's database work is rolled back with its session, and the
middleware stores the request and answers that it waits for approval.
Approving replays the stored request through the app as the approver, with
the approver's own credential: the same route, checks and audit.
"""

import contextlib
import contextvars
import hashlib
import logging
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Dict, Iterable, Optional, Set

from fastapi import HTTPException

from backend.i18n import _

logger = logging.getLogger(__name__)

HOST_COMMAND = "host_command"
# A replayed approved request carries this header with a one-time nonce.
APPROVED_HEADER = "x-sysmanage-fleet-approved"
# The answer to a held request carries this header, so the web UI can say so.
HELD_HEADER = "X-SysManage-Fleet-Held"
MAX_BODY = 1024 * 1024
LEDGER_DAYS = 2

# Commands that only make the agent report what it has (the agent classes
# them as reads): not counted.
_READ_COMMANDS = frozenset(
    {
        "update_os_version",
        "update_hardware",
        "update_user_access",
        "update_software_inventory",
    }
)
_READ_PREFIXES = ("get_", "collect_", "check_", "list_")


# A BaseException on purpose: a route's broad ``except Exception`` must not
# swallow a hold on its way to the middleware.
class RateHeld(BaseException):  # NOSONAR - must escape except Exception
    """This request would take its sender past the threshold: hold it.
    ``whole``: the request itself is aimed at that many hosts at once
    (``hold_whole_request``), rather than the last of many one at a time."""

    def __init__(self, hosts: Optional[int], whole: bool = False):
        super().__init__(hosts)
        self.hosts = hosts
        self.whole = whole


@dataclass
class RequestContext:  # pylint: disable=too-many-instance-attributes
    """What the middleware knows about the request being served."""

    method: str
    path: str
    query: str
    body: Optional[bytes]
    authorization: str
    approved: bool = False
    judged: bool = False
    principal: Optional[str] = None
    hosts: Set[str] = field(default_factory=set)
    # The roles the request's own checks found the sender holds: the
    # approver of a held request must hold them too.
    roles: Set[str] = field(default_factory=set)
    # The response has started: work after it (FastAPI background tasks) can
    # no longer be held, and is not counted.
    responded: bool = False
    # (session, transaction) holding this sender's lock (fleet_rate_lock).
    lock_holding: Any = None


_CONTEXT: contextvars.ContextVar = contextvars.ContextVar(
    "fleet_rate_context", default=None
)
_NONCES: Set[str] = set()
_NONCE_LOCK = threading.Lock()


def bind(ctx: Optional[RequestContext]):
    return _CONTEXT.set(ctx)


def unbind(token) -> None:
    _CONTEXT.reset(token)


def current() -> Optional[RequestContext]:
    return _CONTEXT.get()


@contextlib.contextmanager
def as_system():
    """What is queued inside is the system's doing, not the requester's
    (Bryan, 2026-12-21): neither counted against them nor held.  For work a
    request only sets off that would happen anyway -- a host's approval sends
    it its default repositories and mirrors, a mirror tick sends the syncs
    that are due."""
    token = _CONTEXT.set(None)
    try:
        yield
    finally:
        _CONTEXT.reset(token)


def mark_judged() -> None:
    """Four-eyes judged this request as a whole (a bulk route)."""
    ctx = _CONTEXT.get()
    if ctx is not None:
        ctx.judged = True


def hold_whole_request(hosts: Optional[int], judge: bool = True) -> None:
    """A route (often a licensed engine's, through the services bundle) is
    about to send something to ``hosts`` hosts at once.  Call it BEFORE
    committing anything: when four-eyes would hold a request aimed at that
    many hosts this raises ``RateHeld`` and the middleware stores the whole
    request for a second approver; approving replays it as the approver.
    Outside a request, or while an approved request is replayed, it does
    nothing.  ``judge=False``: only check now, for a route whose own later
    call (after it commits) judges the request; its per-host commands before
    that call are still counted.  ``hosts=None``: the count is not known
    (every host at a federation site that never synced, 28.5 decision of
    2026-12-18) -- held whenever four-eyes is on, never counted as 0."""
    ctx = _CONTEXT.get()
    if ctx is None or ctx.approved or ctx.responded:
        return
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_four_eyes as four_eyes  # noqa: PLC0415
    from backend.services import fleet_four_eyes  # noqa: PLC0415

    if fleet_four_eyes._APPROVING.get():  # pylint: disable=protected-access
        return
    if judge:
        ctx.judged = True  # judged as a whole: its hosts are not counted again
    eng = four_eyes.engine()
    if eng is None:
        return
    if hosts is None:
        if fleet_four_eyes.enabled():
            raise RateHeld(None, whole=True)
        return
    if fleet_four_eyes.needs_approval(eng, int(hosts or 0)):
        raise RateHeld(int(hosts), whole=True)


def note_role(role) -> None:
    """A role check passed during the request (``User.has_role``)."""
    ctx = _CONTEXT.get()
    if ctx is not None:
        ctx.roles.add(str(getattr(role, "value", role)))


def new_nonce() -> str:
    nonce = secrets.token_urlsafe(32)
    with _NONCE_LOCK:
        _NONCES.add(nonce)
    return nonce


def take_nonce(nonce: Optional[str]) -> bool:
    """A replay of an approved request, once."""
    if not nonce:
        return False
    with _NONCE_LOCK:
        if nonce in _NONCES:
            _NONCES.discard(nonce)
            return True
    return False


def is_read(message_type: str, message_data: Dict[str, Any]) -> bool:
    """A message that is not a command, or a command that only reads."""
    if message_type != "command":
        return True
    data = message_data.get("data") if isinstance(message_data, dict) else None
    command = (data or {}).get("command_type") or ""
    return command in _READ_COMMANDS or command.startswith(_READ_PREFIXES)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _principal(ctx: RequestContext) -> Optional[str]:
    """``user:<userid>`` or ``key:<digest of the key>``; None without one."""
    if ctx.principal is not None:
        return ctx.principal or None
    credential = ctx.authorization[len("Bearer ") :]
    # pylint: disable=import-outside-toplevel
    from backend.auth.api_key import looks_like_api_key  # noqa: PLC0415
    from backend.auth.auth_handler import decode_jwt  # noqa: PLC0415

    principal = ""
    if looks_like_api_key(credential):
        digest = hashlib.sha256(credential.encode("utf-8")).hexdigest()[:24]
        principal = f"key:{digest}"
    else:
        try:
            userid = (decode_jwt(credential) or {}).get("user_id")
        except Exception:  # pylint: disable=broad-exception-caught
            userid = None
        principal = f"user:{userid}" if userid else ""
    ctx.principal = principal
    return principal or None


def _counting(ctx: Optional[RequestContext]) -> bool:
    if ctx is None or ctx.approved or ctx.judged:
        return False
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_four_eyes as four_eyes  # noqa: PLC0415
    from backend.services import fleet_four_eyes  # noqa: PLC0415

    if fleet_four_eyes._APPROVING.get():  # pylint: disable=protected-access
        return False
    # The engine first: without it nothing is held (and it costs no read).
    return four_eyes.engine() is not None and fleet_four_eyes.enabled()


def _window_hosts(db, principal: str, since: datetime) -> Set[str]:
    # pylint: disable=import-outside-toplevel
    from backend.persistence.models import FleetCommandLedger  # noqa: PLC0415

    rows = (
        db.query(FleetCommandLedger.host_id)
        .filter(
            FleetCommandLedger.principal == principal,
            FleetCommandLedger.sent_at >= since,
        )
        .distinct()
        .all()
    )
    return {str(row[0]) for row in rows}


def on_command(db, host_id, message_type: str, message_data: Dict[str, Any]) -> None:
    """An outbound message is about to be queued for ``host_id``.  Inside a
    request that counts, record it -- or raise ``RateHeld`` when this host
    takes the sender past the threshold."""
    ctx = _CONTEXT.get()
    if ctx is None or ctx.responded or is_read(message_type, message_data):
        return
    if not _counting(ctx):
        return
    principal = _principal(ctx)
    if principal is None or db is None:
        return
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence.models import FleetCommandLedger  # noqa: PLC0415

    host = str(host_id)
    now = _now()
    _locked_check(db, ctx, principal, {host}, now)
    ctx.hosts.add(host)
    db.add(FleetCommandLedger(principal=principal, host_id=host, sent_at=now))


def _locked_check(db, ctx, principal: str, hosts: Set[str], now) -> None:
    """``_raise_past_threshold`` under the sender's lock, taken in ``db``'s
    transaction and kept until it ends, so the ledger rows written after it
    in that transaction are seen by the sender's next request before it
    counts (two requests at once cannot both pass).  No lock in time: held."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import fleet_rate_lock  # noqa: PLC0415

    try:
        fleet_rate_lock.take(db, ctx, principal)
    except fleet_rate_lock.LockBusy as busy:
        seen = ctx.hosts | hosts
        raise RateHeld(max(len(seen), 2)) from busy
    _raise_past_threshold(db, ctx, principal, hosts, now)


def _raise_past_threshold(db, ctx, principal: str, hosts: Set[str], now) -> None:
    """Raise ``RateHeld`` when ``hosts`` would take ``principal`` past the
    tenant's threshold in its window (with what this request already sent)."""
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_four_eyes as four_eyes  # noqa: PLC0415
    from backend.services import fleet_four_eyes  # noqa: PLC0415

    since = now - timedelta(minutes=fleet_four_eyes.window_minutes())
    seen = _window_hosts(db, principal, since) | ctx.hosts | hosts
    if fleet_four_eyes.needs_approval(four_eyes.engine(), len(seen)):
        raise RateHeld(len(seen))


def counts_now() -> bool:
    """Would a command queued now be counted by the rate hold?  A caller
    that must do work just to find its hosts asks this first."""
    ctx = _CONTEXT.get()
    return ctx is not None and not ctx.responded and _counting(ctx)


def hold_before_commit(db, host_ids: Iterable) -> None:
    """A route that commits something and only THEN queues commands for
    ``host_ids`` calls this before its first commit, in the session that
    commit uses (Bryan's decision 24, 2026-12-18): when those hosts would
    take the sender past the threshold it raises ``RateHeld`` now, so a held
    request has written nothing and approving it does not write it twice.

    Otherwise it reserves those hosts in the ledger, in ``db``'s transaction
    and under the sender's lock (2026-12-18), so the first commit carries
    them: a request from the same sender at the same moment counts them, and
    this one is not held later, after it committed, by a request that slipped
    in between.  The commands are counted again when queued (``on_command``;
    the window counts distinct hosts).  Outside a request that counts it does
    nothing."""
    if db is None or not counts_now():
        return
    ctx = _CONTEXT.get()
    hosts = {str(host) for host in host_ids if host is not None}
    principal = _principal(ctx)
    if not hosts or principal is None:
        return
    now = _now()
    _locked_check(db, ctx, principal, hosts, now)
    # pylint: disable-next=import-outside-toplevel
    from backend.persistence.models import FleetCommandLedger  # noqa: PLC0415

    for host in sorted(hosts - ctx.hosts):
        db.add(FleetCommandLedger(principal=principal, host_id=host, sent_at=now))
    ctx.hosts |= hosts


def prune(db, now: Optional[datetime] = None) -> int:
    """Forget ledger rows older than any window could reach."""
    # pylint: disable=import-outside-toplevel
    from backend.persistence.models import FleetCommandLedger  # noqa: PLC0415

    cutoff = (now or _now()) - timedelta(days=LEDGER_DAYS)
    removed = (
        db.query(FleetCommandLedger)
        .filter(FleetCommandLedger.sent_at < cutoff)
        .delete(synchronize_session=False)
    )
    if removed:
        db.commit()
    return removed


def _requester(ctx: RequestContext) -> SimpleNamespace:
    """Who asked, for the stored request and its audit entry."""
    principal = _principal(ctx) or ""
    userid = principal.split(":", 1)[1] if principal.startswith("user:") else None
    if userid is None:
        # pylint: disable-next=import-outside-toplevel
        from backend.auth.api_key import authenticate_api_key  # noqa: PLC0415

        found = authenticate_api_key(ctx.authorization[len("Bearer ") :]) or {}
        userid = found.get("user_id") or "api-key"
    return SimpleNamespace(id=None, userid=userid)


def store_held(
    ctx: RequestContext, hosts: Optional[int], whole: bool = False
) -> Dict[str, Any]:
    """Store the held request for a second approver; the answer to send.
    ``whole``: the request itself was aimed at ``hosts`` hosts at once."""
    # pylint: disable=import-outside-toplevel
    from backend.persistence.partitions import request_sessionmaker  # noqa: PLC0415
    from backend.services import backup_four_eyes as four_eyes  # noqa: PLC0415
    from backend.services import fleet_four_eyes  # noqa: PLC0415

    stored = {
        "method": ctx.method,
        "path": ctx.path,
        "query": ctx.query,
        "body": (ctx.body or b"").decode("utf-8"),
    }
    user = _requester(ctx)
    name = f"{ctx.method} {ctx.path}"[:200]
    payload = {
        "name": name,
        "hosts": hosts,
        "request": stored,
        "roles": sorted(ctx.roles),
        "whole": whole,
    }
    session_local = request_sessionmaker()
    with session_local() as db:
        row = four_eyes.store_request(
            db, user, None, kind=HOST_COMMAND, payload=payload
        )
        fleet_four_eyes._audit(  # pylint: disable=protected-access
            db,
            user,
            (
                "Fleet-wide request; waits for a second approver"
                if whole
                else "Per-host commands past the threshold; this one waits "
                "for a second approver"
            ),
            {"request_id": str(row.id), "kind": HOST_COMMAND, "name": name,
             "hosts": hosts, "whole": whole, "principal": ctx.principal},
        )  # fmt: skip
        db.commit()
        request_id = str(row.id)
    return {
        "status": four_eyes.AWAITING,
        "request_id": request_id,
        "kind": HOST_COMMAND,
        "hosts": hosts,
        "whole": whole,
        "message": _held_message(hosts, whole),
    }


def _held_message(hosts: Optional[int], whole: bool) -> str:
    if hosts is None:
        return _(
            "This action is aimed at every host at a site that has not yet "
            "reported how many hosts it has, and waits for a second person to "
            "approve it"
        )
    if whole:
        return _(
            "This action is aimed at {count} hosts and waits for a second "
            "person to approve it"
        ).format(count=hosts)
    return _(
        "You have sent commands to {count} hosts one at a time within a "
        "few minutes; this one waits for a second person to approve it"
    ).format(count=hosts)


def _app():
    """The application the approved request is replayed through."""
    # pylint: disable-next=import-outside-toplevel
    from backend.main import app  # noqa: PLC0415

    return app


def _replay(stored: Dict[str, Any], authorization: str) -> Dict[str, Any]:
    """Send the stored request through the app with ``authorization``."""
    # pylint: disable=import-outside-toplevel
    import anyio.from_thread  # noqa: PLC0415
    import httpx  # noqa: PLC0415

    headers = {
        "authorization": authorization,
        "content-type": "application/json",
        APPROVED_HEADER: new_nonce(),
    }
    url = stored["path"] + (f"?{stored['query']}" if stored.get("query") else "")

    async def send():
        transport = httpx.ASGITransport(app=_app())
        async with httpx.AsyncClient(
            transport=transport, base_url="http://fleet-approval"
        ) as client:
            return await client.request(
                stored["method"],
                url,
                content=(stored.get("body") or "").encode("utf-8"),
                headers=headers,
            )

    with anyio.from_thread.start_blocking_portal() as portal:
        response = portal.call(send)
    try:
        body = response.json()
    except ValueError:  # json.JSONDecodeError is a ValueError
        body = response.text[:2000]
    return {"status_code": response.status_code, "body": body}


def perform(
    db, current_user, stored: Dict[str, Any]
) -> Dict[str, Any]:  # pylint: disable=unused-argument
    """Approving a held per-host request: the same request, through the same
    route, as the approver (their own credential, on this approval).  A
    refusal of the approver by the route itself (403) refuses the approval:
    the request stays pending for someone who may."""
    ctx = _CONTEXT.get()
    if ctx is None or not ctx.authorization:
        raise HTTPException(
            status_code=409,
            detail=_("This request can only be approved from a signed-in session"),
        )
    result = _replay(stored, ctx.authorization)
    if result["status_code"] in (401, 403):
        body = result["body"]
        detail = body.get("detail") if isinstance(body, dict) else None
        raise HTTPException(
            status_code=403,
            detail=detail or _("You may not perform this request yourself"),
        )
    return result


def _register() -> None:
    # pylint: disable-next=import-outside-toplevel
    from backend.services import fleet_four_eyes  # noqa: PLC0415

    # No one role: the approver must hold the roles the request's own checks
    # used (stored with it), and the replay runs the route's checks again
    # with the approver's credential.
    fleet_four_eyes.register(
        HOST_COMMAND,
        role=None,
        denied=lambda: _(
            "Permission denied: approving this request takes the roles it uses"
        ),
        perform=perform,
    )


_register()
