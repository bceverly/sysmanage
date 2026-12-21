# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module implements the remote agent communication with the server over
WebSockets with real-time bidirectional communication capabilities.
Enhanced with security validation and secure communication protocols.
"""

import asyncio
import json
import time
from datetime import datetime, timezone

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from backend.api.handlers import handle_os_version_update  # re-export for tests
from backend.api.message_handlers import (
    handle_command_acknowledgment,
    handle_heartbeat,
    handle_system_info,
    validate_host_authentication,
)
from backend.config.config_push import config_push_manager
from backend.i18n import _
from backend.persistence.db import get_db
from backend.persistence.models import Host, InstallationRequest
from backend.security import agent_pq_auth, pq_channel, session_binding
from backend.security.agent_identity import verified_host_id
from backend.security.client_address import request_client_address
from backend.security.communication_security import websocket_security
from backend.services import clock_tracking
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.utils.async_bridge import run_to_completion
from backend.utils.verbosity_logger import get_logger, sanitize_log
from backend.websocket import admission, inbound_throttle, pq_link, pq_upgrade_lane
from backend.websocket import delivery_confirmation as delivery
from backend.websocket.connection_manager import connection_manager
from backend.websocket.messages import ErrorMessage, MessageType, create_message

# Set up logger with verbosity support
logger = get_logger("websocket.agent")
logger.info("Agent WebSocket module initialized")

# Ensure config_push_manager is available for tests
__all__ = ["config_push_manager", "handle_os_version_update"]


# Messages held for a connection before its SYSTEM_INFO: an agent sends a dozen
# first; far more means a session that will never prove its host.
MAX_PENDING_INBOUND = 200

router = APIRouter()  # For authenticated endpoints (will get /api prefix)
public_router = APIRouter()  # For public endpoints (no prefix)


# nosemgrep: sysmanage-route-without-auth -- host token verified, else rate-limited
@public_router.post("/agent/auth")
async def authenticate_agent(request: Request):
    """Connection token (sealed by agents that can, agent_poll_sealed).  Plain
    even with the channel required: the upgrade lane needs one (pq_upgrade_lane)."""
    return await run_in_threadpool(
        agent_pq_auth.issue_plain, issue_connection_token, request
    )


def issue_connection_token(request, hostname, host_id_claim, host_token):
    """The /agent/auth answer, for the plain route and the sealed one."""
    # The real client behind a trusted reverse proxy, never a header anyone
    # can write (Phase 22.2; see client_address).
    client_host = request_client_address(request)

    # Phase 22.2: a VERIFIED agent is limited by host, so the agents behind
    # one NAT address no longer share one allowance; only an agent without an
    # identity yet (first registration, older agents) is counted by address.
    host_id = verified_host_id(host_id_claim, host_token)
    limits = websocket_security.connection_limits()
    if host_id:
        key, limit = f"host:{host_id}", limits["per_host"]
    else:
        key, limit = f"ip:{client_host}", limits["per_address"]

    if websocket_security.is_connection_rate_limited(key, limit):
        # 429, not 200: agents read a token-less 200 as "WebSockets blocked"
        # and fell back to polling (2026-09-29).  The wait is jittered: a
        # fixed 900 s sent every refused agent back in the same second.
        retry_after = websocket_security.retry_after(key)
        return JSONResponse(
            status_code=429,
            content={"error": _("Rate limit exceeded"), "retry_after": retry_after},
            headers={"Retry-After": str(retry_after)},
        )

    websocket_security.record_connection_attempt(key)
    token = websocket_security.generate_connection_token(
        hostname or client_host, client_host, host_id
    )
    return {
        "connection_token": token,
        "expires_in": 3600,
        "websocket_endpoint": "/api/agent/connect",
        # The agent opens the post-quantum channel only when offered (28.23),
        # and then sends this token inside it rather than in the URL.
        "pq_channel": pq_channel.VERSION if pq_link.offered() else 0,
        "pq_channel_token": (
            pq_link.TOKEN_IN_CHANNEL_VERSION if pq_link.offered() else 0
        ),
    }


async def _authenticate_agent_socket(websocket, db, client_host):
    """Check the connection token; on failure audit it, close the socket and
    the session, and return (False, None).  Returns (True, connection_id)."""
    auth_token = websocket.query_params.get("token")
    logger.info("Auth token present", extra={"token_present": bool(auth_token)})
    if not auth_token and pq_link.offered():
        return True, None  # it must come inside the channel (pq_link._open)
    if not auth_token:
        logger.warning(
            "WEBSOCKET_PROTOCOL_ERROR: No auth token provided",
            extra={"client_host": client_host},
        )
        AuditService.log(
            db=db,
            action_type=ActionType.AGENT_MESSAGE,
            entity_type=EntityType.AGENT,
            entity_id=None,
            entity_name="unknown",
            description=_("Agent WebSocket connection attempted without token from %s")
            % client_host,
            result=Result.FAILURE,
            details={"client_host": client_host},
            error_message="No authentication token provided",
            ip_address=client_host,
        )
        db.close()
        await websocket.close(code=4000, reason=_("Authentication token required"))
        return False, None

    logger.info("Validating auth token...")
    is_valid, connection_id, error_msg = websocket_security.validate_connection_token(
        auth_token, client_host
    )
    logger.info("Token validation result", extra={"is_valid": is_valid})
    if is_valid:
        return True, connection_id
    if error_msg:
        logger.debug("Token validation error details available")
    logger.warning(
        "WEBSOCKET_PROTOCOL_ERROR: Authentication failed",
        extra={"client_host": client_host},
    )
    AuditService.log(
        db=db,
        action_type=ActionType.AGENT_MESSAGE,
        entity_type=EntityType.AGENT,
        entity_id=None,
        entity_name="unknown",
        description=_("Agent WebSocket authentication failed from %s") % client_host,
        result=Result.FAILURE,
        details={"client_host": client_host},
        error_message=error_msg,
        ip_address=client_host,
    )
    db.close()
    await websocket.close(code=4001, reason=_("Authentication failed: %s") % error_msg)
    return False, None


async def _agent_message_loop(connection, connection_id, pending, pending_at):
    """Receive and process frames until the connection ends; the first frame
    may already have been read (``pending``) by the channel handshake.  Each
    frame is paced by the connection's inbound limits (28.5)."""
    throttle = inbound_throttle.for_connection(str(connection_id or ""))
    while True:
        if pending is not None:
            data, received_at, pending = pending, pending_at, None
        else:
            data = await connection.websocket.receive_text()
            received_at = time.time()  # clock t4 (23.3): before any parsing
        logger.debug("Received a %d-byte agent message", len(data))  # no content (28.5)
        db = next(get_db())
        try:
            await _process_websocket_message(
                data, connection, db, connection_id, received_at
            )
        finally:
            db.close()
        await throttle.pace(len(data))


# nosemgrep: sysmanage-route-without-auth -- token checked in _authenticate_agent_socket
@router.websocket("/agent/connect")
async def agent_connect(websocket: WebSocket):
    """An agent's WebSocket: authenticated, then its messages processed."""
    logger.info("WebSocket connection attempt started")
    # Resolved exactly as /agent/auth resolves it: the connection token is
    # bound to this address.
    client_host = request_client_address(websocket)
    logger.info(
        "Client host: %s", client_host
    )  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure

    db = next(get_db())
    authenticated, connection_id = await _authenticate_agent_socket(
        websocket, db, client_host
    )
    if not authenticated:
        return

    logger.info("About to accept WebSocket connection...")
    connection = await connection_manager.connect(websocket)
    connection.client_cert_header = websocket.headers.get("x-ssl-client-cert")
    # The host its token was issued to (session_binding; a channel token sets it).
    connection.token_host_id = websocket_security.token_host_id(
        websocket.query_params.get("token")
    )
    connection.binding_enforced = True
    logger.info(
        "WebSocket connection established, connection ID: %s", connection.agent_id
    )
    # 22.2: close the handshake's session (held for the connection's life,
    # ~50 agents exhausted the pool); each message takes its own.
    db.close()

    try:
        # ROADMAP 28.23: a client_hello opens the post-quantum channel and
        # replaces connection.websocket; any other first frame is plain JSON.
        try:
            pending, pending_at = await pq_link.open_channel(
                connection,
                (
                    pq_link.token_check(client_host, connection)
                    if not connection_id
                    else None
                ),
            )
        except pq_channel.ChannelError as error:
            logger.warning(
                "Post-quantum channel refused from %s: %s", client_host, error
            )
            await websocket.close(
                code=pq_link.close_code(error), reason=str(error)[:120]
            )
            return
        await _agent_message_loop(connection, connection_id, pending, pending_at)

    except pq_channel.ChannelError as e:
        # A frame failed authentication: altered, replayed or injected.
        logger.warning("Post-quantum channel broken from %s: %s", client_host, e)
        await websocket.close(code=pq_link.CLOSE_CHANNEL_FAILED, reason=str(e)[:120])
    except WebSocketDisconnect as e:
        # Agent disconnected - normal cleanup handled in finally
        logger.info(
            "WEBSOCKET_COMMUNICATION_ERROR: Agent disconnected normally - WebSocketDisconnect: %s",
            e,
        )
    except RuntimeError as e:
        if "WebSocket is not connected" in str(e):
            # WebSocket was closed (e.g., due to unapproved host) - normal cleanup handled in finally
            logger.info(
                "WEBSOCKET_COMMUNICATION_ERROR: WebSocket connection closed - RuntimeError: %s",
                e,
            )
        else:
            logger.exception(
                "WEBSOCKET_UNKNOWN_ERROR: Unexpected RuntimeError in WebSocket handler: %s",
                e,
                exc_info=True,
            )
            raise
    except Exception as e:
        logger.exception(
            "WEBSOCKET_UNKNOWN_ERROR: Unexpected exception in WebSocket handler: %s",
            e,
            exc_info=True,
        )
        raise
    finally:
        # Clean up
        connection_manager.disconnect(connection.agent_id)
        db.close()


async def _handle_time_sensitive_message(message, connection, db):
    """Heartbeat / command ack on a bound host's TENANT database, else on the
    bootstrap ``db``; SYSTEM_INFO self-routes from its own host_id.  The
    connection is taken off the event loop first (persistence/off_loop.py,
    28.20).  Commits the fresh tenant session (command-ack does not)."""
    from backend.persistence import off_loop, partitions  # noqa: PLC0415

    host_id = getattr(connection, "host_id", None)
    tenant_engine = (
        None
        if message.message_type == MessageType.SYSTEM_INFO or not host_id
        else partitions.tenant_engine_for_host(host_id)
    )
    if tenant_engine is None:
        if message.message_type != MessageType.SYSTEM_INFO:  # it takes its own
            await off_loop.take_connection(db)
        await _handle_message_by_type(message, connection, db)
        return

    tenant_db = sessionmaker(bind=tenant_engine)()
    try:
        await off_loop.take_connection(tenant_db)
        await _handle_message_by_type(message, connection, tenant_db)
        tenant_db.commit()
    except Exception:
        tenant_db.rollback()
        raise
    finally:
        tenant_db.close()


def _observe_clock(raw_message, connection, db, received_at, is_valid, error):
    """Feed a heartbeat's timestamps to the clock measurement (Phase 23.3).

    A heartbeat REFUSED for its timestamp is the most important case: its
    host is more than 30 minutes off.  Its own timestamp still gives a
    coarse offset, so that host is reported instead of silently unmeasured."""
    if received_at is None or not isinstance(raw_message, dict):
        return
    if raw_message.get("message_type") != "heartbeat":
        return
    if is_valid:
        clock_tracking.observe(connection, raw_message.get("clock"), received_at)
    elif error and "timestamp" in error and getattr(connection, "host_id", None):
        from backend.persistence.partitions import (  # noqa: PLC0415
            tenant_engine_for_host,
        )

        clock_tracking.observe_refused(
            connection, raw_message.get("timestamp"), received_at
        )
        # The refused heartbeat never reaches handle_heartbeat: persist here.
        engine = tenant_engine_for_host(connection.host_id) or db.get_bind()
        clock_tracking.persist_if_due(connection, engine)
        logger.warning(
            "Heartbeat refused for its timestamp from host %s: clock offset ~%s ms",
            connection.host_id,
            (clock_tracking.current(connection) or {}).get("offset_ms"),
        )


async def _process_websocket_message(
    data, connection, db, connection_id, received_at=None
):
    """Process a single WebSocket message from the agent."""
    try:
        raw_message = json.loads(data)
        if await session_binding.refuse_unbound(
            raw_message, connection
        ) or await pq_upgrade_lane.refuse(raw_message, connection):
            return  # another host's key, or a report from the upgrade lane

        # Validate message integrity and structure
        is_valid, validation_error = websocket_security.validate_message_integrity(
            raw_message, connection_id or connection.agent_id
        )
        _observe_clock(
            raw_message, connection, db, received_at, is_valid, validation_error
        )
        if not is_valid:
            error_msg = ErrorMessage(
                "message_validation_failed",
                validation_error or _("Message failed security validation"),
            )
            await connection.send_message(error_msg.to_dict())
            # Sent again it fails again: the agent must not keep resending it.
            if isinstance(raw_message, dict):
                await delivery.confirm(
                    connection, raw_message.get("message_id"), delivery.REJECTED
                )
            return
        delivery.note_system_info(connection, raw_message)

        message = create_message(raw_message)
        message_size = len(data)
        logger.info(
            "Received message type: %s (size: %d bytes)",
            message.message_type,
            message_size,
        )

        # Heartbeats, system_info and command acks are handled at once, not
        # queued: acks especially, against the server's 60-second ack window.
        if message.message_type in [
            MessageType.HEARTBEAT,
            MessageType.SYSTEM_INFO,
            MessageType.COMMAND_ACKNOWLEDGMENT,
        ]:
            await _handle_time_sensitive_message(message, connection, db)
            outcome = delivery.STORED
        else:
            # Queue all other messages for background processing -- in a
            # worker thread (Phase 22.2: the insert + commit on the event loop
            # was 41% of its time at 2,000 agents).  Awaited, so one agent's
            # messages still queue in order.
            outcome = await asyncio.to_thread(
                _enqueue_inbound_message, message, connection, db
            )
        # Only now is it safe for the agent to forget it; a failure above
        # raised, so nothing is confirmed and the agent sends it again.
        await delivery.confirm(connection, message.message_id, outcome)

    except (json.JSONDecodeError, RecursionError):  # too deep: fuzz, ROADMAP 28.7
        error_msg = ErrorMessage("invalid_json", _("Message must be valid JSON"))
        await connection.send_message(error_msg.to_dict())

    except Exception as exc:
        # Error processing message from agent
        logger.exception("Error processing message: %s", exc, exc_info=True)
        error_msg = ErrorMessage("processing_error", _("Failed to process the message"))
        try:
            await connection.send_message(error_msg.to_dict())
        except Exception as send_exc:
            logger.exception("Failed to send error message: %s", send_exc)


def _buffer_until_registered(message, connection) -> None:
    """Hold a message that arrived before SYSTEM_INFO registration finished
    (see ``_enqueue_inbound_message``); ``flush_pending_inbound_messages``
    sends it on once the connection knows its host."""
    existing = getattr(connection, "_pending_inbound_messages", None)
    if not isinstance(existing, list):
        existing = []
        connection._pending_inbound_messages = (  # pylint: disable=protected-access
            existing
        )
    # Bounded: a session that never proves its host (Phase 22.0 refuses it)
    # must not be able to grow this without limit.
    if len(existing) >= MAX_PENDING_INBOUND:
        logger.warning(
            "Dropped %s from unregistered connection %s: buffer full",
            message.message_type,
            connection.agent_id,
        )
        return
    existing.append(message)
    logger.info(
        "Buffered %s message from connection %s -- registration not "
        "yet complete (connection.hostname is None)",
        message.message_type,
        connection.agent_id,
    )


def _claims_another_host(message, connection) -> bool:
    """Phase 22.0: a verified session speaks only for its own host."""
    claimed = (message.data or {}).get("host_id")
    bound = getattr(connection, "host_id", None)
    if claimed and bound and str(claimed) != str(bound):
        logger.warning(
            "Dropped %s claiming host %s on the session of host %s",
            message.message_type,
            sanitize_log(claimed),
            sanitize_log(bound),
        )
        return True
    return False


def _enqueue_inbound_message(message, connection, db):
    """
    Enqueue an inbound message for background processing.
    WebSocket thread should ONLY queue messages, not process them.

    If the WebSocket connection has not yet completed SYSTEM_INFO
    registration (``connection.hostname`` still ``None``), non-handshake
    messages are buffered on the connection instead of enqueued.
    Without this, messages that race ahead of registration end up
    persisted with ``_connection_info.hostname=null`` and the inbound
    processor's NULL-host_id path discards them as "Missing hostname
    and host_id" -- losing data entirely (the OS section of theol9
    surfaced this: every ``os_version_update`` was dropped because the
    agent fired it ~340 ms before the SYSTEM_INFO handler set
    ``connection.hostname``).  Buffered messages are flushed by
    ``flush_pending_inbound_messages`` once registration completes.

    SYSTEM_INFO messages are exempt from buffering -- they ARE the
    registration handshake, and buffering them would deadlock the
    connection.  In production they take a separate immediate-handler
    path (``_handle_message_by_type``) and never arrive here, but this
    function is also exercised directly by unit tests, so the guard
    keeps the behavior correct in both call paths.
    """
    if not connection.hostname and message.message_type != MessageType.SYSTEM_INFO:
        _buffer_until_registered(message, connection)
        return delivery.BUFFERED
    if _claims_another_host(message, connection):
        return delivery.REJECTED

    from backend.websocket.queue_enums import Priority, QueueDirection
    from backend.websocket.queue_operations import QueueOperations

    queue_ops = QueueOperations()

    # Store connection information in the message data for later use
    message_data = message.data.copy() if message.data else {}
    message_data["_connection_info"] = {
        "agent_id": connection.agent_id,
        "host_id": (
            str(connection.host_id) if getattr(connection, "host_id", None) else None
        ),
        "hostname": connection.hostname,
        "ipv4": connection.ipv4,
        "ipv6": connection.ipv6,
        "platform": connection.platform,
    }

    # Enqueue for background processing
    # Phase 22.2: a verified session knows its host, so the message is queued
    # WITH it -- into the host's own queue (its tenant database when bound).
    # Host-less rows went through a separate path drained 10 per second for
    # the whole server: the intake ceiling the scale harness measured.
    host_id = getattr(connection, "host_id", None)
    target_db, own_session = _host_queue_session(host_id, db)
    try:
        if delivery.already_queued(
            target_db if target_db is not None else db, message.message_id
        ):
            # A resend whose first copy did arrive (its confirmation was lost).
            return delivery.STORED
        queue_ops.enqueue_message(
            message_type=message.message_type,
            message_data=message_data,
            direction=QueueDirection.INBOUND,
            host_id=host_id if target_db is not None else None,
            priority=(
                Priority.HIGH
                if message.message_type == MessageType.SYSTEM_INFO
                else Priority.NORMAL
            ),
            message_id=message.message_id,
            db=target_db if target_db is not None else db,
            # The handshake just proved this host exists -- skip re-checking.
            host_verified=target_db is not None,
        )
        # Commit the enqueue NOW.  ``enqueue_message`` only FLUSHES when handed
        # a session -- the commit is the caller's job.  We must not rely on a
        # later handler committing this same session: for a tenant-bound host
        # the time-sensitive handlers (heartbeat/ack) commit a different one,
        # so this would otherwise be silently rolled back -- losing the
        # agent's inventory/OS updates entirely.
        (target_db if target_db is not None else db).commit()
    finally:
        if own_session:
            target_db.close()

    logger.info(
        "Enqueued %s message from connection %s for background processing",
        message.message_type,
        connection.agent_id,
    )
    return delivery.STORED


def _host_queue_session(host_id, db):
    """``(session, owned)`` for the queue a bound host's messages belong in:
    its tenant database when it is bound to one, else ``db``.  ``(None,
    False)`` when there is no host or its tenant cannot be resolved right now --
    the message is then queued host-less on ``db`` (the slower path that
    resolves the host later), never dropped."""
    if host_id is None:
        return None, False
    from backend.persistence.partitions import (  # noqa: PLC0415
        tenant_engine_for_host,
    )

    try:
        engine = tenant_engine_for_host(host_id)
    except Exception:  # pylint: disable=broad-exception-caught
        logger.error(
            "Could not resolve the tenant of host %s; queuing its message "
            "host-less on the bootstrap queue instead",
            sanitize_log(host_id),
            exc_info=True,
        )
        return None, False
    if engine is None:
        return db, False
    return sessionmaker(bind=engine)(), True


def flush_pending_inbound_messages(connection, db):
    """Drain any pre-registration buffered messages on the connection.

    Called from the SYSTEM_INFO handler once ``connection.hostname`` and
    ``connection.host_id`` have been populated, so the messages can be
    re-enqueued with a complete ``_connection_info`` snapshot.

    Type-check the buffer with ``isinstance(..., list)`` instead of
    relying on ``getattr(..., None)`` -- Mock-based connection fixtures
    in the unit tests auto-create attributes on access and would return
    a Mock instead of None, which then fails ``len()``.
    """
    pending = getattr(connection, "_pending_inbound_messages", None)
    if not isinstance(pending, list) or not pending:
        return
    connection._pending_inbound_messages = []  # pylint: disable=protected-access
    logger.info(
        "Flushing %d buffered inbound messages for connection %s (host=%s)",
        len(pending),
        connection.agent_id,
        connection.hostname,
    )
    for buffered in pending:
        _enqueue_inbound_message(buffered, connection, db)


async def _handle_message_by_type(message, connection, db):
    """
    Handle time-sensitive messages that need immediate processing.

    Called for HEARTBEAT, SYSTEM_INFO, and COMMAND_ACKNOWLEDGMENT messages.
    All other message types are queued and processed by the inbound processor.
    """
    if message.message_type == MessageType.SYSTEM_INFO:
        await _handle_system_info_message(message, connection, db)

    elif message.message_type == MessageType.HEARTBEAT:
        logger.info("Calling handle_heartbeat")
        # Add message_id to the data so the handler can access it
        heartbeat_data = message.data.copy()
        heartbeat_data["message_id"] = message.message_id
        await handle_heartbeat(db, connection, heartbeat_data)

    elif message.message_type == MessageType.COMMAND_ACKNOWLEDGMENT:
        # Process acks immediately - they are time-sensitive (60-second window)
        # and the message_id (which references the outbound message to acknowledge)
        # is at the top level, not inside message.data, so it would be lost
        # if enqueued through the normal background processing pipeline.
        ack_data = {"message_id": message.message_id}
        await handle_command_acknowledgment(db, connection, ack_data)
        # Commit the ack status change - mark_acknowledged() skips commit when
        # a session is provided, and the WebSocket handler uses a long-lived
        # session, so we must commit explicitly (same pattern as handle_heartbeat).
        db.commit()

    else:
        # This should never happen - log a warning
        logger.warning(
            "Unexpected message type in _handle_message_by_type: %s. "
            "This function should only be called for HEARTBEAT and SYSTEM_INFO messages.",
            message.message_type,
        )


def _extract_host_identifier(message_data, connection, db):
    """Extract hostname and host_id from message data or connection."""
    hostname = message_data.get("hostname")
    host_id = message_data.get("host_id")

    # Fall back to connection hostname
    if not hostname and not host_id and connection and connection.hostname:
        hostname = connection.hostname
        logger.debug("Using connection hostname for validation: %s", hostname)

    # Try to look up by IP address
    if not hostname and not host_id and connection:
        hostname = _lookup_host_by_ip(connection, db)

    return hostname, host_id


def _lookup_host_by_ip(connection, db):
    """Look up host by IP address and return hostname if found."""

    if connection.ipv4:
        logger.debug("Attempting host lookup by IPv4: %s", connection.ipv4)
        host_by_ip = db.query(Host).filter(Host.ipv4 == connection.ipv4).first()
        if host_by_ip:
            logger.debug("Found host by IPv4 address: %s", host_by_ip.fqdn)
            return host_by_ip.fqdn

    if connection.ipv6:
        logger.debug("Attempting host lookup by IPv6: %s", connection.ipv6)
        host_by_ip = db.query(Host).filter(Host.ipv6 == connection.ipv6).first()
        if host_by_ip:
            logger.debug("Found host by IPv6 address: %s", host_by_ip.fqdn)
            return host_by_ip.fqdn

    return None


def _get_connection_info(connection):
    """Gather connection info for audit logging."""
    connection_info = {}
    if not connection:
        return connection_info

    attrs = ["hostname", "ipv4", "ipv6", "platform", "agent_id"]
    for attr in attrs:
        value = getattr(connection, attr, None)
        if value:
            key = f"connection_{attr}" if attr != "agent_id" else attr
            connection_info[key] = value
    return connection_info


def _validate_hostname_match(hostname, host):
    """Validate that hostname matches the host record."""
    if not hostname:
        return True

    hostname_lower = hostname.lower()
    fqdn_lower = host.fqdn.lower()
    short_name = fqdn_lower.split(".")[0]

    return hostname_lower in {fqdn_lower, short_name}


def _log_missing_host_info(db, message_data, connection):
    """Log audit entry for missing host info."""
    connection_info = _get_connection_info(connection)
    AuditService.log(
        db=db,
        action_type=ActionType.AGENT_MESSAGE,
        entity_type=EntityType.AGENT,
        entity_id=None,
        entity_name="unknown",
        description=_("Agent message validation failed: missing hostname and host_id"),
        result=Result.FAILURE,
        details={
            "message_data_keys": list(message_data.keys()) if message_data else [],
            **connection_info,
        },
        error_message="Message missing both hostname and host_id",
    )


def _log_unregistered_host(db, hostname, host_id):
    """Log audit entry for unregistered host."""
    host_name = hostname or f"host_id:{host_id}"
    AuditService.log(
        db=db,
        action_type=ActionType.AGENT_MESSAGE,
        entity_type=EntityType.AGENT,
        entity_id=None,
        entity_name=host_name,
        description=_("Agent message from unregistered host: {hostname}").format(
            hostname=host_name
        ),
        result=Result.FAILURE,
        details={"hostname": hostname, "host_id": str(host_id) if host_id else None},
        error_message="Host not registered",
    )


def _log_unapproved_host(db, host, hostname):
    """Log audit entry for unapproved host."""
    AuditService.log(
        db=db,
        action_type=ActionType.AGENT_MESSAGE,
        entity_type=EntityType.HOST,
        entity_id=str(host.id),
        entity_name=hostname,
        description=_("Agent message from unapproved host: {hostname}").format(
            hostname=hostname
        ),
        result=Result.FAILURE,
        details={"hostname": hostname, "approval_status": host.approval_status},
        error_message="Host not approved",
    )


async def _validate_and_get_host(message_data, connection, db):  # NOSONAR
    """
    Validate host registration and approval status for inventory messages.

    Returns:
        tuple: (host_object, error_message) - host_object is None if validation fails
    """
    from sqlalchemy import func

    logger.debug(
        "Validating host with message data keys: %s",
        list(message_data.keys()) if message_data else [],
    )

    hostname, host_id = _extract_host_identifier(message_data, connection, db)
    logger.debug("Extracted hostname=%s, host_id=%s for validation", hostname, host_id)

    # Must have either hostname or host_id
    if not hostname and not host_id:
        logger.error("Message missing both hostname and host_id - cannot validate host")
        _log_missing_host_info(db, message_data, connection)
        return None, ErrorMessage(
            "missing_host_info",
            _("Message must include hostname or host_id for host validation"),
        )

    # Refresh database session
    db.expire_all()
    db.flush()

    # Look up host
    host = None
    if host_id is not None:
        logger.debug("Validating message with host_id: %s", host_id)
        host = db.query(Host).filter(Host.id == host_id).first()

        if not host:
            logger.warning(
                "Host ID %s not found - sending stale host_id error", host_id
            )
            return None, ErrorMessage(
                "host_not_registered", _("Host ID no longer valid - please re-register")
            )

        if not _validate_hostname_match(hostname, host):
            logger.warning(
                "Host ID %s hostname mismatch (expected: %s, got: %s)",
                host_id,
                host.fqdn,
                hostname,
            )
            return None, ErrorMessage(
                "host_not_registered",
                _("Host ID and hostname mismatch - please re-register"),
            )

        logger.info(
            "Host ID validation successful for host %s (ID: %s)", host.fqdn, host_id
        )
    else:
        logger.info("No host_id provided, validating by hostname: %s", hostname)
        host = db.query(Host).filter(func.lower(Host.fqdn) == hostname.lower()).first()

    if not host:
        host_name = hostname or f"host_id:{host_id}"
        logger.warning(
            "Host %s not registered - sending registration required error", host_name
        )
        _log_unregistered_host(db, hostname, host_id)
        return None, ErrorMessage(
            "host_not_registered", _("Host must register before sending inventory data")
        )

    if host.approval_status != "approved":
        logger.warning(
            "Host %s not approved (status: %s) - sending approval required error",
            host.fqdn,
            host.approval_status,
        )
        _log_unapproved_host(db, host, hostname)
        return None, ErrorMessage(
            "host_not_approved", _("Host registration pending approval")
        )

    return host, None


async def _handle_system_info_message(message, connection, db):
    """Handle system info message with error handling."""
    logger.info(
        "Calling handle_system_info - IMMEDIATE PROCESSING for connection registration"
    )
    # Phase 22.2 admission control: in a reconnect storm, registrations are
    # spread at a steady rate; this agent's reply just comes later.  Before
    # the handler touches the database, so a waiting agent holds no connection.
    waited = await admission.gate().wait_turn()
    if waited:
        logger.debug("Registration admitted after %.1f s (reconnect storm)", waited)
    try:
        # Process system_info immediately for connection registration
        # This is critical to ensure the connection manager is updated
        # before any outbound messages are processed
        response = await handle_system_info(db, connection, message.data)
        if response:
            await connection.send_message(response)
            logger.info(
                "handle_system_info response sent: %s",
                response.get("message_type"),
            )

            # If this was a successful registration, log the connection manager state
            if response.get("message_type") == "registration_success":
                logger.info(
                    "Agent registered successfully - connection manager now has hostnames: %s",
                    list(connection_manager.hostname_to_agent.keys()),
                )
        logger.info("handle_system_info completed successfully")
    except Exception as e:
        logger.exception("Error in handle_system_info: %s", e, exc_info=True)
        raise


class InstallationCompletionRequest(BaseModel):
    """Request from agent when installation completes."""

    request_id: str
    success: bool
    result_log: str


# nosemgrep: sysmanage-route-without-auth -- host token: validate_host_authentication
@router.post("/agent/installation-complete")
def handle_installation_completion(
    request: InstallationCompletionRequest,
    agent_request: Request,
    db: Session = Depends(get_db),
):
    """
    Handle completion notification from agent using host token authentication.

    This endpoint is called by the agent when a package installation request completes.
    The agent passes back the request_id (UUID) and the result log.
    """
    try:
        # Extract host token from Authorization header
        auth_header = agent_request.headers.get("Authorization")
        if not auth_header or not auth_header.startswith("Bearer "):
            raise HTTPException(
                status_code=401, detail=_("Missing or invalid authorization header")
            )

        host_token = auth_header.replace("Bearer ", "")

        # Create mock message data for validation
        message_data = {
            "host_token": host_token,
            "hostname": "agent",  # This will be validated against stored hostname
        }

        # Create mock connection object for validation
        class MockConnection:
            def __init__(self):
                self.client_host = (
                    agent_request.client.host if agent_request.client else "unknown"
                )

            async def send_message(self, _message):
                # There is no WebSocket here: this HTTP route answers the
                # refusal itself (403 below).  Without this an unknown host
                # token raised AttributeError and the agent got a 500.
                await asyncio.sleep(0)

        # Validate host authentication (a coroutine: run on a loop of its own,
        # since this plain handler is in FastAPI's thread pool)
        validation_result = run_to_completion(
            validate_host_authentication(db, MockConnection(), message_data)
        )
        is_valid, token_host = validation_result  # an empty token names no host
        if not is_valid or token_host is None:
            raise HTTPException(
                status_code=403, detail=_("Invalid host authentication")
            )
        # Find the installation request: one made of THIS host (28.5)
        installation_request = (
            db.query(InstallationRequest)
            .filter(InstallationRequest.id == request.request_id)
            .filter(InstallationRequest.host_id == token_host.id)
            .first()
        )

        if not installation_request:
            raise HTTPException(
                status_code=404,
                detail=_("Installation request not found: %s") % request.request_id,
            )

        # Update the request with completion data
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        installation_request.completed_at = now
        installation_request.status = "completed" if request.success else "failed"
        installation_request.result_log = request.result_log

        # The outcome is the request's: InstallationPackage only lists the
        # packages (it has no status or completed_at columns -- this used to
        # set both on each package, and neither was ever saved).
        db.commit()

        logger.info(
            "Installation completion processed for request %s: %s",
            request.request_id,
            "success" if request.success else "failed",
        )

        return {"status": "success", "message": _("Installation completion recorded")}

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error processing installation completion: %s", e)
        raise HTTPException(status_code=500, detail=_("Internal server error")) from e
