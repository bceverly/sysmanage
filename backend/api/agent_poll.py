# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""HTTP transport for agents whose network will not pass a WebSocket Upgrade.

WHY THIS EXISTS
---------------
The agent normally holds one outbound WebSocket to 443 and everything -- both
directions -- rides that socket.  Some corporate proxies refuse to tunnel it.
Measured against a real HTTP CONNECT proxy that returns 403 to the tunnel
request, the agent gets::

    InvalidProxyStatus: proxy rejected connection: HTTP 403

and has no connection at all.  Not a degraded one: none.  Every command, every
inventory update, every heartbeat is simply undeliverable, and the host is
invisible until somebody changes the proxy policy.

That is the last hole in "outbound 443 and nothing else": the port is right, but
the *protocol* is what gets blocked.

WHAT THIS IS NOT
----------------
Not a second messaging system.  Server and agent already exchange everything
through a durable queue -- ``enqueue_message`` / ``dequeue_messages_for_host`` --
and the WebSocket handler is only a transport that drains it.  So this endpoint
drains the same queue over an ordinary POST.  A message does not know or care
which transport carried it, which is what keeps the two paths from drifting into
different behavior.

Registration already happens over plain REST, so an agent that cannot open a
WebSocket can still enroll and then poll: the whole lifecycle stays on ordinary
HTTP that any proxy will pass.

WHY POST AND NOT SSE OR LONG-POLL-BY-DEFAULT
--------------------------------------------
A plain request/response POST is the thing proxies are least likely to interfere
with -- no Upgrade, no chunked streaming, no long-lived socket to time out.
``max_wait`` allows a *bounded* long poll for latency, but it is optional and
capped: a proxy that kills idle connections at 30s degrades to more frequent
short polls rather than to a broken agent.
"""

from __future__ import annotations

import contextvars
import math
import uuid
from typing import Any, Dict, List, Optional, Protocol

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from backend.i18n import _
from backend.persistence.db import get_db
from backend.persistence.models import Host
from backend.persistence.partitions import tenant_engine_for_host
from backend.security import agent_mtls, host_credential, session_binding
from backend.security.client_address import request_client_address
from backend.security.communication_security import websocket_security
from backend.services import host_public_address
from backend.utils.log_sanitize import scrub
from backend.utils.verbosity_logger import get_logger
from backend.websocket import (
    delivery_confirmation,
    inbound_throttle,
    poll_presence,
    pq_link,
)
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_manager import server_queue_manager

logger = get_logger(__name__)

router = APIRouter()

# How many queued commands one poll may carry.  Bounded so a host that has been
# offline for a week cannot produce a single multi-megabyte response that a
# proxy then truncates.
MAX_MESSAGES_PER_POLL = 50

# Upper bound on the caller's long-poll hint.  Kept under the 30s idle timeout
# common to corporate proxies and load balancers: exceeding it turns a working
# poll into a connection the middlebox silently drops.
MAX_WAIT_SECONDS = 25


class PolledMessage(BaseModel):
    """One agent -> server message, in the same envelope the WebSocket carries."""

    message_type: str
    data: Dict[str, Any] = Field(default_factory=dict)
    message_id: Optional[str] = None


class PollRequest(BaseModel):
    host_id: str
    messages: List[PolledMessage] = Field(default_factory=list)
    max_wait: int = 0


class PollResponse(BaseModel):
    messages: List[Dict[str, Any]] = Field(default_factory=list)
    poll_interval: int = 5


# Set while agent_poll_sealed.py dispatches an opened sealed call, so a
# handler can tell it arrived inside the post-quantum seal.
SEALED_CALL: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "sysmanage_sealed_agent_call", default=False
)


def refuse_plain_if_required() -> None:
    """With "refuse agents without the channel" on, a plain (unsealed) agent
    REST call is refused: otherwise plain HTTPS would be the way round it."""
    if pq_link.required() and not SEALED_CALL.get():
        raise HTTPException(
            status_code=426,
            detail={
                "code": "pq_channel_required",
                "message": "post-quantum authentication is required: this "
                "agent cannot seal its requests (upgrade the agent)",
            },
        )


class ClaimsHost(Protocol):  # pylint: disable=too-few-public-methods
    """A request body naming the host it is for (every agent route's)."""

    host_id: str


def _authenticated_host_id(
    request: Request,
    payload: ClaimsHost,
    authorization: Optional[str],
) -> str:
    """Validate the agent's connection token; return the host id it claims.

    The same token the WebSocket path issues via ``/agent/auth`` -- deliberately,
    so switching transport does not mean switching trust model.  The CLAIM is
    only trusted once ``_verify_host`` has matched it to the host's own secret.

    ``validate_connection_token`` returns ``(is_valid, connection_id, error)``.
    This used to test the tuple itself, which is always truthy, so ANY non-empty
    bearer string was accepted (found 2026-09-29).
    """
    token = None
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail=_("Missing agent connection token"))

    client_host = request.client.host if request.client else "unknown"
    is_valid = websocket_security.validate_connection_token(token, client_host)[0]
    # For _verify_host: the host this token was issued to (session_binding).
    request.state.token_host_id = websocket_security.token_host_id(token)
    try:
        host_id = str(uuid.UUID(str(payload.host_id)))
    except ValueError:
        is_valid = False
        host_id = None
    if not is_valid:
        # Deliberately says "authentication failed" rather than naming the
        # credential type: a log line that mentions a token beside a client
        # address is what secret-scanning rules look for, and the wording buys
        # nothing an operator needs -- this endpoint has exactly one way to
        # authenticate, so "failed" is unambiguous.
        logger.warning(
            "Agent poll rejected: authentication failed from %s for host %s",
            scrub(client_host),
            scrub(payload.host_id),
        )
        raise HTTPException(
            status_code=401, detail=_("Invalid or expired connection token")
        )
    return host_id


def _refuse_unbound(host: Host, request: Request) -> None:
    """A key-enrolled host is served only with a connection token issued to
    it (security/session_binding.py): its host token and an anonymous token
    are not enough -- for polls and the secret routes alike."""
    token_host_id = getattr(request.state, "token_host_id", None)
    if not session_binding.bound(host, token_host_id):
        logger.warning(
            "Agent poll rejected: host %s has an agent key and this connection "
            "token was not issued to it",
            scrub(str(host.id)),
        )
        raise HTTPException(
            status_code=401, detail=_("Invalid or expired connection token")
        )


def _verify_host(
    db: Session,
    host_id: str,
    host_secret: Optional[str],
    request: Optional[Request] = None,
    *,
    certificate_bootstrap: bool = False,
) -> Host:
    """The caller must hold THIS host's own secret, not just any agent's.

    A connection token only proves "some agent authenticated" -- ``/agent/auth``
    is public and takes the hostname from a header -- so on its own it would let
    one host poll as another: drain its queue (which can carry deployed keys
    and certificates) and speak for it.  The host token is the per-host secret
    issued at approval; the WebSocket path identifies hosts by it too.
    """
    host = db.query(Host).filter(Host.id == uuid.UUID(host_id)).first()
    expected = getattr(host, "host_token", None)
    if not host_credential.matches(host_secret, expected):
        logger.warning(
            "Agent poll rejected: host %s not found or its credential did not match",
            scrub(host_id),
        )
        raise HTTPException(
            status_code=401, detail=_("Host authentication failed for this poll")
        )
    if request is not None:
        _refuse_unbound(host, request)
        _check_certificate(db, host, request, certificate_bootstrap)
    return host


def _check_certificate(
    db: Session, host: Host, request: Request, certificate_bootstrap: bool
) -> None:
    """Agent mutual TLS (25.10): what this request presented, under the host's
    tenant's mode.  ``certificate_bootstrap`` lets the certificate endpoint
    serve a host that holds no unexpired certificate on its token alone, even
    when certificates are enforced -- otherwise a new or expired host could
    never get one."""
    decision = agent_mtls.check_host(
        host, request.headers.get(agent_mtls.CLIENT_CERT_HEADER)
    )
    if decision.noted:
        db.commit()
    if decision.allowed:
        return
    if certificate_bootstrap and agent_mtls.allow_bootstrap(decision, host):
        return
    raise HTTPException(
        status_code=403, detail={"code": decision.code, "message": decision.message}
    )


def _host_session(host_id: str, db: Session) -> Session:
    """The session holding this host's row and queue: its TENANT database when
    it is bound to one.  The request's ``db`` is the bootstrap database, where a
    tenant host does not exist -- inbound messages were silently dropped there
    (the enqueue refuses an unknown host) and its queue could never be read."""
    try:
        engine = tenant_engine_for_host(host_id)
    except Exception as exc:  # noqa: BLE001 - logged loudly by the resolver
        raise HTTPException(
            status_code=503, detail=_("Tenant routing is temporarily unavailable")
        ) from exc
    return sessionmaker(bind=engine)() if engine is not None else db


# No response_model=: the `-> PollResponse` return annotation below already
# tells FastAPI (>= 0.89) what to serialize, and stating it twice means the two
# can drift.
# Agent route: the connection token (_authenticated_host_id) and the host's
# own token (_verify_host) authenticate it; no user login exists here.
# nosemgrep: sysmanage-route-without-auth -- agent tokens checked in the handler
@router.post("/agent/poll")
def agent_poll(
    request: Request,
    payload: PollRequest,
    authorization: Optional[str] = Header(default=None),
    x_host_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> PollResponse:
    """Exchange queued messages in both directions over one ordinary POST.

    Inbound messages are enqueued exactly as the WebSocket handler enqueues
    them, so the existing inbound processor handles them without knowing which
    transport delivered them. Outbound messages are dequeued and marked sent,
    the same bookkeeping ``outbound_processor`` performs.
    """
    # The WebSocket refuses an agent without the post-quantum channel; polling
    # must too, or refusing the upgrade would be the way round it.  Agents
    # that can seal their polls use /agent/poll-sealed.
    refuse_plain_if_required()
    return serve_poll(request, payload, authorization, x_host_token, db)


def serve_poll(
    request: Request,
    payload: PollRequest,
    authorization: Optional[str],
    host_token: Optional[str],
    db: Session,
) -> PollResponse:
    """One poll, after its transport is accepted: plain (agent_poll) or sealed
    (agent_poll_sealed.py) -- the same checks and queue work either way."""
    host_id = _authenticated_host_id(request, payload, authorization)
    host_db = _host_session(host_id, db)
    try:
        host = _verify_host(host_db, host_id, host_token, request)
        _pace(request, host_id, payload)
        # The host's public IP is the address this poll came from (2026-12-14).
        host_public_address.note_polled_address(host, request_client_address(request))
        response = _exchange(host_db, host_id, payload)
        host_db.commit()
    finally:
        if host_db is not db:
            host_db.close()
    poll_presence.touch(host_id)
    return response


def _pace(request: Request, host_id: str, payload: PollRequest) -> None:
    """429 when this host is polling faster than its inbound limits (28.5);
    checked after the host is verified, so nobody can spend another host's
    allowance."""
    try:
        size = int(request.headers.get("content-length") or 0)
    except ValueError:
        size = 0
    wait = inbound_throttle.for_polling_host(host_id).admit(
        max(1, len(payload.messages)), size
    )
    if wait > 0:
        retry_after = str(max(1, math.ceil(wait)))
        raise HTTPException(
            status_code=429,
            detail=_("Rate limit exceeded"),
            headers={"Retry-After": retry_after},
        )


def _agent_data(data: Dict[str, Any]) -> Dict[str, Any]:
    """A polled message's data without ``_connection_info``: on the WebSocket
    the server writes that key from the session, so whatever an agent puts
    there itself is never taken as the server's word (28.5)."""
    return {key: value for key, value in data.items() if key != "_connection_info"}


def _exchange(host_db: Session, host_id: str, payload: PollRequest) -> PollResponse:
    """Both directions of one poll, on the host's own database."""
    # --- agent -> server -------------------------------------------------
    accepted = 0
    for message in payload.messages:
        try:
            if delivery_confirmation.already_queued(host_db, message.message_id):
                accepted += 1  # a resend whose first poll's answer was lost
                continue
            server_queue_manager.enqueue_message(
                message_type=message.message_type,
                message_data=_agent_data(message.data),
                direction=QueueDirection.INBOUND,
                host_id=host_id,
                db=host_db,
            )
            accepted += 1
        except Exception:  # pylint: disable=broad-except
            # Loud, with context: a silently dropped inbound message is
            # indistinguishable from an agent that never sent it.
            logger.exception(
                "Could not enqueue polled message %s from host %s",
                scrub(message.message_type),
                scrub(host_id),
            )

    # --- server -> agent -------------------------------------------------
    pending = server_queue_manager.dequeue_messages_for_host(
        host_id=host_id,
        direction=QueueDirection.OUTBOUND,
        limit=MAX_MESSAGES_PER_POLL,
        db=host_db,
    )

    outbound: List[Dict[str, Any]] = []
    for queued in pending:
        outbound.append(
            {
                "message_id": queued.message_id,
                "message_type": queued.message_type,
                "data": queued.message_data,
            }
        )
        server_queue_manager.mark_sent(queued.message_id, db=host_db)

    if accepted or outbound:
        logger.debug(
            "Agent poll for host %s: accepted %d, returned %d",
            scrub(host_id),
            accepted,
            len(outbound),
        )

    # Ask a busy agent back sooner. A queue that still has work should not wait
    # out the idle interval before draining the rest.
    interval = 1 if len(outbound) >= MAX_MESSAGES_PER_POLL else 5
    return PollResponse(messages=outbound, poll_interval=interval)
