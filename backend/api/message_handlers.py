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
from typing import Optional

from sqlalchemy import update
from sqlalchemy.orm import Session

from backend.api.message_handlers_core import (
    handle_heartbeat,
    handle_system_info,
    validate_host_authentication,
)
from backend.i18n import _
from backend.persistence import models
from backend.persistence.models import Host, MessageQueue, SoftwareInstallationLog
from backend.services.audit_service import ActionType, AuditService, EntityType, Result

# Re-export core handlers for backwards compatibility
from backend.utils.verbosity_logger import sanitize_log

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
    "handle_installation_status",
]


def command_type_of(message_data: dict) -> Optional[str]:
    """The command a result belongs to, from either place agents put it."""
    return message_data.get("command_type") or (message_data.get("data") or {}).get(
        "command_type"
    )


def command_type_from_queue(db, message_data: dict) -> Optional[str]:
    """Recover the command type by correlating on ``command_id``.

    Agents do NOT echo ``command_type`` on a result -- verified against a live
    agent 2026-08-28, where every inbound result carried ``command_type: None``
    and config-profile results were therefore dropped on the floor: marked
    completed, no run row, no drift finding.

    They DO echo ``command_id``, which is the ENVELOPE's message_id. So the
    command type is recoverable from the command we sent, without needing every
    deployed agent to be upgraded first.

    THE INVARIANT THIS DEPENDS ON: a dispatcher must pass its envelope's
    message_id to ``enqueue_message`` as ``message_id=``. That is not automatic
    -- enqueue_message mints a fresh uuid when the caller omits it, and a queue
    row carrying that second uuid is unreachable from the id the agent sends
    back. The config-management dispatchers omitted it and every result they
    produced was silently unmatchable. Each of the three now has a test pinning
    the two ids together; a new dispatcher needs the same.

    Returns None rather than raising: a result whose command we can no longer
    find is not worth failing the queue processor over.
    """
    command_id = message_data.get("command_id")
    if not command_id:
        return None
    try:
        row = (
            db.query(models.MessageQueue)
            .filter(models.MessageQueue.message_id == str(command_id))
            .first()
        )
        if row is None or not row.message_data:
            return None
        payload = json.loads(row.message_data)
        return (payload.get("data") or {}).get("command_type")
    except Exception:  # pylint: disable=broad-except
        logger.debug("Could not correlate command_id %s to a command", command_id)
        return None


_BACKUP_COMMANDS = ("backup_configure", "backup_run", "backup_restore")


def _is_backup_command(db, message_data: dict) -> bool:
    return (
        command_type_of(message_data) in _BACKUP_COMMANDS
        or command_type_from_queue(db, message_data) in _BACKUP_COMMANDS
    )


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


async def handle_command_result(db, connection, message_data: dict):  # NOSONAR
    """Handle command execution result from agent.

    ``db`` is the caller's session -- tenant-routed by the queue processor when
    multi-tenancy is on -- and is used for ALL downstream handlers so a bound
    host's command results land in its tenant database.  The caller owns the
    session lifecycle (we never open or close our own)."""
    logger.info(
        "Command result from %s: %s",
        getattr(connection, "hostname", "unknown"),
        {
            k: (
                v
                if k
                not in ["packages", "package_managers", "child_hosts", "capabilities"]
                else f"<{len(v) if isinstance(v, list) else 'dict'} items>"
            )
            for k, v in message_data.items()
        },
    )

    # Phase 5: route Pro+ scheduler-dispatched results back to their
    # originating engine.  The dispatcher in proplus_dispatch.py registers
    # a correlation by the queue's message_id; the agent echoes that ID
    # back as command_id.  If we have a match, the engine handles it and
    # we're done -- otherwise let normal handler routing run.
    command_id = message_data.get("command_id")
    _close_out_command(db, connection, command_id)
    if command_id:
        try:
            from backend.services.proplus_dispatch import route_proplus_command_result

            if route_proplus_command_result(command_id, message_data, db):
                return None
        except Exception as exc:
            logger.warning("Pro+ command_result routing failed: %s", exc)

    # Phase 20.1 config profiles.  Routed on command_type rather than on a
    # field in the payload: a successful run and a refused one look nothing
    # alike (the latter is just {"success": false, "reason": ...}), so shape
    # sniffing would silently drop every failure.
    if (
        command_type_of(message_data) == "apply_config_profile"
        or command_type_from_queue(db, message_data) == "apply_config_profile"
    ):
        logger.info("Detected config profile result, routing to handler")
        from backend.api.handlers import handle_config_profile_result

        return await handle_config_profile_result(db, connection, message_data)

    # Phase 21.1 S4 query packs. Routed on command_type for the same reason
    # config profiles are: a successful run and a refused one look nothing
    # alike, so sniffing the payload shape would silently drop every failure.
    if (
        command_type_of(message_data) == "run_query_pack"
        or command_type_from_queue(db, message_data) == "run_query_pack"
    ):
        logger.info("Detected query pack result, routing to handler")
        from backend.api.handlers import handle_query_pack_result

        return await handle_query_pack_result(db, connection, message_data)

    # Phase 23.3 S5 clock resync: close the resync row it answers.
    if (
        command_type_of(message_data) == "resync_clock"
        or command_type_from_queue(db, message_data) == "resync_clock"
    ):
        from backend.services import clock_resync  # noqa: PLC0415

        try:
            clock_resync.record_result(db, message_data)
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception(
                "Clock resync result could not be recorded for %s",
                getattr(connection, "hostname", "unknown"),
            )
        return None

    # 28.16 G24: the agent's answer to a release upgrade closes its job.
    if (
        command_type_of(message_data) == "os_release_upgrade"
        or command_type_from_queue(db, message_data) == "os_release_upgrade"
    ):
        from backend.services import release_upgrade_service  # noqa: PLC0415

        try:
            if release_upgrade_service.record_result(
                db, getattr(connection, "host_id", None), message_data
            ):
                db.commit()
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception(
                "Release upgrade result could not be recorded for %s",
                getattr(connection, "hostname", "unknown"),
            )
        return None

    # Repair package manager (2026-11-13): the health after the repair.
    if (
        command_type_of(message_data) == "repair_package_manager"
        or command_type_from_queue(db, message_data) == "repair_package_manager"
    ):
        from backend.services import package_manager_repair  # noqa: PLC0415

        try:
            if package_manager_repair.record_result(
                db, getattr(connection, "host_id", None), message_data
            ):
                db.commit()
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception(
                "Package manager repair result could not be recorded for %s",
                getattr(connection, "hostname", "unknown"),
            )
        return None

    # Equip for backup: the agent's answer to installing restate.
    if (
        command_type_of(message_data) == "equip_backup"
        or command_type_from_queue(db, message_data) == "equip_backup"
    ):
        from backend.services import backup_equip  # noqa: PLC0415

        try:
            if backup_equip.record_result(
                db, getattr(connection, "host_id", None), message_data
            ):
                db.commit()
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception(
                "Equip for backup result could not be recorded for %s",
                getattr(connection, "hostname", "unknown"),
            )
        return None

    # Can the host reach its backup storage?  (services/backup_reach.py)
    if (
        command_type_of(message_data) == "check_backup_storage"
        or command_type_from_queue(db, message_data) == "check_backup_storage"
    ):
        from backend.services import backup_reach  # noqa: PLC0415

        try:
            if backup_reach.record_result(
                db, getattr(connection, "host_id", None), message_data
            ):
                db.commit()
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception(
                "Backup storage reach result could not be recorded for %s",
                getattr(connection, "hostname", "unknown"),
            )
        return None

    # A fresh capability report the server asked for (after restate was
    # installed, or Check again on the Backups page).
    if (
        command_type_of(message_data) == "get_capabilities"
        or command_type_from_queue(db, message_data) == "get_capabilities"
    ):
        from backend.services import agent_capability_service  # noqa: PLC0415

        try:
            if agent_capability_service.record_refresh(
                db, getattr(connection, "host_id", None), message_data
            ):
                db.commit()
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception(
                "Capability report could not be refreshed for %s",
                getattr(connection, "hostname", "unknown"),
            )
        return None

    # Phase 24 backups: the agent's answer to a queued backup command (for
    # backup_configure, the acknowledgment itself).
    if _is_backup_command(db, message_data):
        from backend.services import backup_results  # noqa: PLC0415

        try:
            if backup_results.record_command_result(db, message_data):
                db.commit()
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception(
                "Backup command result could not be recorded for %s",
                getattr(connection, "hostname", "unknown"),
            )
        return None

    # Phase 21.3 malware scans, routed on command_type like query packs: a
    # refused scan and a completed one look nothing alike.
    if (
        command_type_of(message_data) == "run_malware_scan"
        or command_type_from_queue(db, message_data) == "run_malware_scan"
    ):
        from backend.api.handlers import handle_malware_scan_result

        return await handle_malware_scan_result(db, connection, message_data)

    if command_type_of(message_data) in (
        "quarantine_file",
        "restore_file",
    ) or command_type_from_queue(db, message_data) in (
        "quarantine_file",
        "restore_file",
    ):
        from backend.api.handlers import handle_quarantine_result

        return await handle_quarantine_result(db, connection, message_data)

    # The antivirus memory floor: the swap SysManage asked for is made, so the
    # deploy it held back goes out now (av_swap).
    if (
        command_type_of(message_data) == "ensure_swap"
        or command_type_from_queue(db, message_data) == "ensure_swap"
    ):
        from backend.services import av_auto_deploy  # noqa: PLC0415

        try:
            if av_auto_deploy.record_swap_result(db, message_data):
                db.commit()
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception("Antivirus swap result could not be recorded for %s",
                             getattr(connection, "hostname", "unknown"))  # fmt: skip
        return None

    # Phase 21.3 antivirus auto-deploy: an automatic deploy is done only when
    # the agent says its plan succeeded.  Recorded, then normal handling
    # continues (a Deploy-button plan matches no record and is untouched).
    if (
        command_type_of(message_data) == "apply_deployment_plan"
        or command_type_from_queue(db, message_data) == "apply_deployment_plan"
    ):
        from backend.services import av_auto_deploy

        try:
            if av_auto_deploy.record_result(db, message_data):
                db.commit()
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception(
                "Antivirus auto-deploy result could not be recorded for %s",
                getattr(connection, "hostname", "unknown"),
            )
        # Phase 23.3 S5b: the same for a fleet NTP policy plan.
        from backend.services import ntp_policy  # noqa: PLC0415

        try:
            if ntp_policy.record_result(db, message_data):
                db.commit()
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception(
                "NTP policy result could not be recorded for %s",
                getattr(connection, "hostname", "unknown"),
            )
        # Phase 23.1 S6: and for a smartmontools install.
        from backend.services import smartmontools_install  # noqa: PLC0415

        try:
            if smartmontools_install.record_result(db, message_data):
                db.commit()
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception(
                "smartmontools install result could not be recorded for %s",
                getattr(connection, "hostname", "unknown"),
            )

    # Check if this is a script execution result
    if "execution_id" in message_data:
        logger.info("Detected script execution result, routing to script handler")
        # Import here to avoid circular imports
        from backend.api.handlers import handle_script_execution_result

        return await handle_script_execution_result(db, connection, message_data)

    # Check if this is a virtualization support result
    result_data = message_data.get("result", {})
    if result_data is None:
        result_data = {}

    if "supported_types" in result_data or "capabilities" in result_data:
        logger.info("Detected virtualization support result, routing to handler")
        from backend.api.handlers import handle_virtualization_support_update

        return await handle_virtualization_support_update(db, connection, message_data)

    # Check if this is a child hosts list result
    if "child_hosts" in result_data:
        logger.info("Detected child hosts list result, routing to handler")
        from backend.api.handlers import handle_child_hosts_list_update

        return await handle_child_hosts_list_update(db, connection, message_data)

    # Check if this is a child host control result (start/stop/restart/delete)
    # This must be checked BEFORE the creation result check since control results
    # also have child_name and child_type in them
    command_type = message_data.get("command_type") or message_data.get("data", {}).get(
        "command_type"
    )
    if command_type in [
        "start_child_host",
        "stop_child_host",
        "restart_child_host",
        "delete_child_host",
    ]:
        logger.info(
            "Detected child host control result (%s), routing to handler", command_type
        )
        from backend.api.handlers.child_host_handlers import (
            handle_child_host_delete_result,
            handle_child_host_restart_result,
            handle_child_host_start_result,
            handle_child_host_stop_result,
        )

        handler_map = {
            "start_child_host": handle_child_host_start_result,
            "stop_child_host": handle_child_host_stop_result,
            "restart_child_host": handle_child_host_restart_result,
            "delete_child_host": handle_child_host_delete_result,
        }

        return await handler_map[command_type](db, connection, message_data)

    # Check if this is a child host creation result
    # This must be checked AFTER control commands since they also have child_name/child_type
    if "child_name" in result_data and result_data.get("child_type"):
        # Only route to creation handler if it's not a control command result
        # Control commands are already handled above
        if command_type not in [
            "start_child_host",
            "stop_child_host",
            "restart_child_host",
            "delete_child_host",
        ]:
            logger.info("Detected child host creation result, routing to handler")
            from backend.api.handlers import handle_child_host_created

            return await handle_child_host_created(db, connection, message_data)

    # Check if this is a WSL enable result
    if "reboot_required" in result_data and result_data.get("success") is not None:
        # Check if this looks like a WSL enable result (not a generic reboot status)
        if command_type == "enable_wsl":
            logger.info("Detected WSL enable result, routing to handler")
            from backend.api.handlers import handle_wsl_enable_result

            return await handle_wsl_enable_result(db, connection, message_data)

    # Check if this is a LXD initialize result
    if command_type == "initialize_lxd":
        logger.info("Detected LXD initialize result, routing to handler")
        from backend.api.handlers import handle_lxd_initialize_result

        return await handle_lxd_initialize_result(db, connection, message_data)

    # Check if this is a VMM initialize result
    if command_type == "initialize_vmm":
        logger.info("Detected VMM initialize result, routing to handler")
        from backend.api.handlers import handle_vmm_initialize_result

        return await handle_vmm_initialize_result(db, connection, message_data)

    # Check if this is a KVM initialize result
    if command_type == "initialize_kvm":
        logger.info("Detected KVM initialize result, routing to handler")
        from backend.api.handlers import handle_kvm_initialize_result

        return await handle_kvm_initialize_result(db, connection, message_data)

    # GPG Key Management (Slice 3b): flip gpg_key_assignment.status from the
    # agent's install/remove command result.  OSS status update only.
    if command_type in ("install_gpg_key", "remove_gpg_key"):
        logger.info(
            "Detected GPG key command result (%s), routing to handler", command_type
        )
        from backend.api.handlers.gpg_key_handlers import handle_gpg_key_command_result

        return await handle_gpg_key_command_result(db, connection, message_data)

    logger.info("PACKAGE_DEBUG: message_data keys: %s", list(message_data.keys()))
    logger.info(
        "PACKAGE_DEBUG: result_data type: %s, keys: %s",
        type(result_data),
        list(result_data.keys()) if isinstance(result_data, dict) else "N/A",
    )

    # Package COLLECTION results carry ``packages`` as a dict keyed by
    # package_manager (apt / dnf / fwupd / ...).  ``apply_updates``
    # command_results also have a top-level ``packages`` key but it's a
    # LIST of package names ("started in background" acknowledgment).
    # Without this dict-shape check we mis-route the apply_updates
    # result into ``handle_package_collection``, which then crashes on
    # ``packages.keys()`` with ``'list' object has no attribute 'keys'``.
    def _is_collection_shape(payload):
        if not isinstance(payload, dict):
            return False
        pkgs = payload.get("packages")
        pkg_mgrs = payload.get("package_managers")
        if isinstance(pkgs, dict) or isinstance(pkg_mgrs, dict):
            return True
        # ``package_managers`` as a list is the legacy "platform supports
        # these managers" shape used by collection -- accept that too.
        if isinstance(pkg_mgrs, list) and pkg_mgrs:
            return True
        return False

    if _is_collection_shape(message_data) or _is_collection_shape(result_data):
        logger.info("Detected package collection result, routing to package handler")
        # Import here to avoid circular imports
        from backend.api.handlers import handle_package_collection

        # For new message format, merge result data into message_data for backwards compatibility
        if result_data and (
            "packages" in result_data or "package_managers" in result_data
        ):
            combined_data = {**message_data, **result_data}
        else:
            combined_data = message_data

        return handle_package_collection(db, connection, combined_data)

    # Regular command result - just acknowledge
    return {
        "message_type": "command_result_ack",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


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
            "message": _("Failed to process diagnostic result: %s") % str(e),
            "data": {},
        }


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

    if original_msg:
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
    else:
        logger.warning(
            "ACK RECEIVED for UNKNOWN message: message_id=%s, from=%s",
            sanitize_log(message_id),
            sanitize_log(hostname),
        )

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

    return {
        "message_type": "command_acknowledgment_received",
        "message_id": message_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


async def handle_installation_status(  # NOSONAR
    db: Session, connection, message_data: dict
):
    """Handle package installation status update from agent."""
    from backend.utils.host_validation import validate_host_id

    # Check for host_id in message data (agent-provided)
    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": _("Host not registered"),
            "data": {},
        }

    installation_id = message_data.get("installation_id")
    status = message_data.get("status")
    package_name = message_data.get("package_name")
    error_message = message_data.get("error_message")
    installed_version = message_data.get("installed_version")
    installation_log = message_data.get("installation_log")

    logger.info(
        "Package installation status from %s: %s - %s (%s)",
        getattr(connection, "hostname", "unknown"),
        package_name,
        status,
        installation_id,
    )

    if not installation_id:
        logger.error("Package installation status missing installation_id")
        return {
            "message_type": "error",
            "error_type": "missing_installation_id",
            "message": _("Missing installation_id in package installation status"),
            "data": {},
        }

    try:
        # Find the installation log entry
        installation_log_entry = (
            db.query(SoftwareInstallationLog)
            .filter(SoftwareInstallationLog.installation_id == installation_id)
            .first()
        )

        if not installation_log_entry:
            logger.warning(
                "Installation log entry not found for installation_id: %s",
                installation_id,
            )
            return {
                "message_type": "error",
                "error_type": "installation_not_found",
                "message": _("Installation log entry not found for ID: %s")
                % installation_id,
                "data": {},
            }

        # Update the installation log with the new status
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        installation_log_entry.status = status
        installation_log_entry.updated_at = now

        if status == "installing":
            installation_log_entry.started_at = now
        elif status in ["completed", "failed"]:
            installation_log_entry.completed_at = now
            installation_log_entry.success = status == "completed"

            if error_message:
                installation_log_entry.error_message = error_message
            if installed_version:
                installation_log_entry.installed_version = installed_version
            if installation_log:
                installation_log_entry.installation_log = installation_log

        # Commit the changes
        db.commit()

        logger.info(
            "Updated package installation status: %s -> %s (ID: %s)",
            package_name,
            status,
            installation_id,
        )

        # Log significant package installation status changes (not "installing" state)
        if status in ["completed", "failed"]:
            hostname = getattr(connection, "hostname", "unknown")
            host_id_value = getattr(connection, "host_id", None)

            AuditService.log(
                db=db,
                action_type=ActionType.AGENT_MESSAGE,
                entity_type=EntityType.PACKAGE,
                entity_id=str(installation_id),
                entity_name=package_name or "unknown",
                description=_(
                    "Package installation {status} on agent {hostname}"
                ).format(status=status, hostname=hostname),
                result=Result.SUCCESS if status == "completed" else Result.FAILURE,
                details={
                    "installation_id": str(installation_id),
                    "package_name": package_name,
                    "status": status,
                    "installed_version": installed_version,
                    "host_id": str(host_id_value) if host_id_value else None,
                    "hostname": hostname,
                },
                error_message=error_message if status == "failed" else None,
            )

        return {
            "message_type": "package_installation_status_ack",
            "timestamp": now.isoformat(),
            "installation_id": installation_id,
            "status": "updated",
        }

    except Exception as e:
        db.rollback()
        logger.exception(
            "Error updating package installation status for %s: %s", installation_id, e
        )
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to update package installation status: %s") % str(e),
            "data": {},
        }
