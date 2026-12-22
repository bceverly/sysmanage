# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Message handlers for SysManage agent WebSocket communication.
Handles various message types received from agents.

This module is the main entry point that re-exports handlers from sub-modules:
- Core handlers (authentication, system_info, heartbeat) from message_handlers_core
"""

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session

from backend.api.message_handlers_core import (
    handle_heartbeat,
    handle_system_info,
    validate_host_authentication,
)
from backend.api.message_handlers_results import (
    _BACKUP_COMMANDS,
    _is_backup_command,
    command_type_from_queue,
    command_type_of,
    record_deployment_plan_result,
    route_by_command_type,
    route_by_result_shape,
    route_to_proplus,
    summarize_result,
)
from backend.i18n import _
from backend.persistence.models import Host, MessageQueue
from backend.services import command_policy_refusals

# Re-export core handlers for backwards compatibility
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket import inbound_identity

# Use standard logger that respects /etc/sysmanage.yaml configuration
logger = logging.getLogger(__name__)

# Export all handlers for use by message router
__all__ = [
    "validate_host_authentication",
    "handle_system_info",
    "handle_heartbeat",
    "handle_command_result",
    "handle_config_acknowledgment",
    "handle_diagnostic_result",
    "handle_command_acknowledgment",
    # Command-type helpers, re-exported from message_handlers_results.
    "command_type_of",
    "command_type_from_queue",
    "_BACKUP_COMMANDS",
    "_is_backup_command",
]


def _close_out_command(db, connection, command_id) -> None:
    """A result proves the agent received its command: close the queue row.

    Without this, a command whose acknowledgment arrived after the queue ran
    out of retries stayed FAILED even when the agent reported success
    (production, 2026-10-16: 11 of 11 updates installed, row "failed").
    Never fails the result handling it rides on.
    """
    if not command_id:
        return
    from backend.websocket.queue_manager import (  # noqa: PLC0415
        server_queue_manager,
    )

    try:
        # A savepoint: the caller owns (and commits) this session, and a
        # failure here must not roll back the result handling it rides on.
        with db.begin_nested():
            server_queue_manager.complete_on_result(
                str(command_id), getattr(connection, "host_id", None), db
            )
    except Exception:  # pylint: disable=broad-except
        logger.exception(
            "Could not close the queue row for command %s", sanitize_log(command_id)
        )


def _answers_another_hosts_command(db, connection, command_id) -> bool:
    """28.5: a result may only answer a command sent to its own host.  The
    command id is the outbound queue row's, and that row names the host it
    went to; every recorder below finds its record by that id alone."""
    host_id = getattr(connection, "host_id", None)
    other = inbound_identity.command_for_other_host(db, command_id, host_id)
    if other is None:
        return False
    inbound_identity.refuse(
        "answers a command sent to another host", "command_result", host_id, command_id
    )
    return True


async def handle_command_result(db, connection, message_data: dict):  # NOSONAR
    """Handle command execution result from agent.

    ``db`` is the caller's session -- tenant-routed by the queue processor when
    multi-tenancy is on -- and is used for ALL downstream handlers so a bound
    host's command results land in its tenant database.  The caller owns the
    session lifecycle (we never open or close our own)."""
    # Identifiers only: a result can carry script output or secrets (28.5).
    logger.info(
        "Command result from %s: command_id=%s success=%s",
        getattr(connection, "hostname", "unknown"),
        message_data.get("command_id"),
        message_data.get("success"),
    )
    # codeql[py/clear-text-logging-sensitive-data] the result's field NAMES only, never their values
    logger.debug("Command result fields: %s", sorted(summarize_result(message_data)))

    # Phase 5: route Pro+ scheduler-dispatched results back to their
    # originating engine.  If an engine handles it we're done -- otherwise
    # let normal handler routing run.
    command_id = message_data.get("command_id")
    if _answers_another_hosts_command(db, connection, command_id):
        return {"message_type": "error", "error_type": "command_not_found", "data": {}}
    _close_out_command(db, connection, command_id)
    # Refused by the host's own command policy (28.3): recorded as such; the
    # command's own handling below still sees the agent's refusal.
    command_policy_refusals.record_if_refused(db, connection, message_data)
    if command_id and route_to_proplus(
        command_id, message_data, db, getattr(connection, "host_id", None)
    ):
        return None

    handled, response = await route_by_command_type(db, connection, message_data)
    if handled:
        return response

    record_deployment_plan_result(db, connection, message_data)
    return await route_by_result_shape(db, connection, message_data)


async def handle_config_acknowledgment(connection, message_data: dict):  # NOSONAR
    """Handle configuration acknowledgment from agent."""
    logger.info(
        "Configuration acknowledged by %s: %s",
        getattr(connection, "hostname", "unknown"),
        message_data.get("status", "unknown"),
    )

    return {
        "message_type": "config_ack_received",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


async def handle_diagnostic_result(db: Session, connection, message_data: dict):
    """Handle diagnostic collection result from agent."""
    from backend.api.diagnostics import process_diagnostic_result

    logger.info(
        "Diagnostic collection result from %s: %s",
        getattr(connection, "hostname", "unknown"),
        {
            k: v for k, v in message_data.items() if k != "data"
        },  # Log metadata without full data
    )

    try:
        # Process the diagnostic result on the caller's (tenant-routed) session.
        await process_diagnostic_result(db, message_data)

        # Update host diagnostics request status to completed if we have a host_id
        if hasattr(connection, "host_id") and connection.host_id:
            stmt = (
                update(Host)
                .where(Host.id == connection.host_id)
                .values(diagnostics_request_status="completed")
            )
            db.execute(stmt)
            db.commit()

        return {
            "message_type": "diagnostic_result_ack",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "processed",
        }
    except Exception as e:
        logger.exception(
            "Error processing diagnostic result from %s: %s",
            getattr(connection, "hostname", "unknown"),
            e,
        )

        # Mark diagnostics request as failed if we have a host_id
        if hasattr(connection, "host_id") and connection.host_id:
            try:
                stmt = (
                    update(Host)
                    .where(Host.id == connection.host_id)
                    .values(diagnostics_request_status="failed")
                )
                db.execute(stmt)
                db.commit()
            except Exception as db_error:
                logger.exception(
                    "Failed to update diagnostics request status to failed: %s",
                    db_error,
                )

        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to process diagnostic result"),
            "data": {},
        }


def _log_ack_received(original_msg, message_id, hostname) -> None:
    """Log an acknowledgment, with the command it answers when we know it."""
    if not original_msg:
        logger.warning(
            "ACK RECEIVED for UNKNOWN message: message_id=%s, from=%s",
            sanitize_log(message_id),
            sanitize_log(hostname),
        )
        return
    try:
        msg_data = (
            json.loads(original_msg.message_data)
            if isinstance(original_msg.message_data, str)
            else original_msg.message_data
        )
        command_type = msg_data.get("data", {}).get("command_type", "unknown")
        if command_type == "create_child_host":
            distribution = (
                msg_data.get("data", {})
                .get("parameters", {})
                .get("distribution", "unknown")
            )
            logger.info(
                "ACK RECEIVED for create_child_host: message_id=%s, distribution=%s, from=%s, current_status=%s",
                sanitize_log(message_id),
                distribution,
                sanitize_log(hostname),
                original_msg.status,
            )
        else:
            logger.info(
                "ACK RECEIVED: message_id=%s, command_type=%s, from=%s, current_status=%s",
                sanitize_log(message_id),
                command_type,
                sanitize_log(hostname),
                original_msg.status,
            )
    except Exception as e:
        logger.info(
            "ACK RECEIVED: message_id=%s, from=%s (could not parse details: %s)",
            sanitize_log(message_id),
            sanitize_log(hostname),
            str(e),
        )


def _log_ack_processed(success, message_id, hostname, status_before) -> None:
    """Log whether the acknowledged message could be marked completed."""
    if success:
        logger.info(
            "ACK PROCESSED: message %s marked as completed from %s%s",
            sanitize_log(message_id),
            sanitize_log(hostname),
            (
                f" (late: was {status_before})"
                if status_before not in (None, "sent", "completed")
                else ""
            ),
        )
    else:
        logger.warning(
            "ACK FAILED: Could not mark message %s as acknowledged from %s - may not exist or wrong status",
            sanitize_log(message_id),
            sanitize_log(hostname),
        )


async def handle_command_acknowledgment(  # NOSONAR
    db: Session, connection, message_data: dict
):
    """
    Handle command acknowledgment from agent.

    When the agent receives a command, it sends an acknowledgment back to confirm receipt.
    This allows us to mark the message as completed and avoid retrying it.

    Args:
        db: Database session
        connection: The WebSocket connection
        message_data: The acknowledgment message data containing 'message_id'

    Returns:
        Acknowledgment response dict
    """
    from backend.websocket.queue_manager import server_queue_manager

    message_id = message_data.get("message_id")
    hostname = getattr(connection, "hostname", "unknown")

    if not message_id:
        logger.warning(
            "Command acknowledgment from %s missing message_id", sanitize_log(hostname)
        )
        return {
            "message_type": "error",
            "error_type": "missing_message_id",
            "message": _("Missing message_id in command acknowledgment"),
            "data": {},
        }

    # Look up the original message to get command details for logging
    original_msg = db.query(MessageQueue).filter_by(message_id=message_id).first()
    _log_ack_received(original_msg, message_id, hostname)

    # Phase 22.0: a session may acknowledge only its OWN host's commands --
    # never another host's (which would silently drop that host's work).
    session_host = getattr(connection, "host_id", None)
    if (
        original_msg is not None
        and original_msg.host_id is not None
        and (session_host is None or str(original_msg.host_id) != str(session_host))
    ):
        logger.warning(
            "Refused acknowledgment of message %s for host %s from session of host %s",
            sanitize_log(message_id),
            sanitize_log(original_msg.host_id),
            sanitize_log(session_host),
        )
        return {
            "message_type": "error",
            "error_type": "not_your_message",
            "message": _("This session cannot acknowledge another host's message"),
            "data": {},
        }

    # Mark the message as acknowledged (completed) -- late too: see
    # queue_operations.close_out_late.
    status_before = original_msg.status if original_msg is not None else None
    success = server_queue_manager.mark_acknowledged(message_id, db=db)

    _log_ack_processed(success, message_id, hostname, status_before)

    return {
        "message_type": "command_acknowledgment_received",
        "message_id": message_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
