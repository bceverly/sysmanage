# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Infrastructure data handlers for SysManage agent communication.
Handles script execution results, reboot status, certificates, and host role data.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from backend.api.error_constants import TIMEZONE_UTC_SUFFIX, error_host_not_registered
from backend.i18n import _
from backend.persistence.models import Host, HostCertificate, HostRole
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket import inbound_identity

# Logger for debugging - use existing root logger configuration
debug_logger = logging.getLogger("debug_logger")


def _host_not_registered_error() -> dict:
    """Error response for a message from a host that is not registered."""
    return {
        "message_type": "error",
        "error_type": "host_not_registered",
        "message": error_host_not_registered(),
        "data": {},
    }


def _duplicate_execution_error(db: Session, execution_uuid):
    """Return an error when this execution UUID was already processed."""
    if not execution_uuid:
        return None
    from backend.persistence.models import ScriptExecutionLog

    # Check if we've already processed this execution UUID
    existing_execution = (
        db.query(ScriptExecutionLog)
        .filter(ScriptExecutionLog.execution_uuid == execution_uuid)
        .filter(ScriptExecutionLog.status.in_(["completed", "failed"]))
        .first()
    )
    if not existing_execution:
        return None
    debug_logger.error(
        "Duplicate script execution result received for UUID %s, ignoring",
        execution_uuid,
    )
    return {
        "message_type": "error",
        "error_type": "duplicate_execution",
        "message": _("Script execution result with UUID %s already processed")
        % execution_uuid,
        "data": {},
    }


def _find_script_result_host(db: Session, connection, message_data: dict):
    """Find the host a script result came from: the connection's own host.

    28.5: never a host name from the message body -- a compromised agent
    could name any host.  Returns ``(host, None)`` or ``(None, error)``.
    """
    host_id = getattr(connection, "host_id", None)
    host = db.query(Host).filter(Host.id == host_id).first() if host_id else None
    if host is not None:
        return host, None
    # Unresolvable: say so loudly (with the ids), never guess a host.
    debug_logger.error(
        "Script result for execution %s refused: the connection's host %s is %s",
        sanitize_log(str(message_data.get("execution_id"))),
        sanitize_log(str(host_id)),
        "not on record" if host_id else "not identified",
    )
    return None, _host_not_registered_error()


def _update_execution_log(execution_log, execution_id, message_data: dict) -> None:
    """Fill an existing script execution log entry from the result."""
    debug_logger.info(
        "Updating existing script execution log for execution_id: %s",
        execution_id,
    )
    execution_log.status = (
        "completed" if message_data.get("success", False) else "failed"
    )
    execution_log.exit_code = message_data.get("exit_code")
    execution_log.stdout_output = message_data.get("stdout", "")
    execution_log.stderr_output = message_data.get("stderr", "")
    execution_log.execution_time = message_data.get("execution_time")
    execution_log.shell_used = message_data.get("shell_used")
    execution_log.error_message = message_data.get("error")
    execution_log.timed_out = message_data.get("timeout", False)
    execution_log.completed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    execution_log.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)

    # Set started_at if not already set
    if not execution_log.started_at:
        execution_log.started_at = execution_log.completed_at


def _store_execution_log(db: Session, host, execution_id, message_data: dict):
    """Update the execution log entry for this result, or create one."""
    # Find existing script execution log entry by execution_id
    from backend.persistence.models import ScriptExecutionLog

    execution_log = (
        db.query(ScriptExecutionLog)
        .filter(ScriptExecutionLog.execution_id == execution_id)
        .first()
    )

    if execution_log and str(execution_log.host_id) != str(host.id):
        # 28.5: a host reports only its own executions.
        inbound_identity.refuse(
            "names another host's script execution",
            "script_execution_result",
            host.id,
            execution_id,
        )
        return None
    if execution_log:
        # Update existing entry
        _update_execution_log(execution_log, execution_id, message_data)
        return execution_log

    # Create new entry (fallback for cases where execution wasn't properly logged)
    debug_logger.warning(
        "No existing execution log found for execution_id: %s, creating new entry",
        execution_id,
    )
    execution_log = ScriptExecutionLog(
        host_id=host.id,
        saved_script_id=message_data.get("script_id"),  # May be None for ad-hoc scripts
        script_name=message_data.get("script_name", "Unknown"),
        script_content="",  # Not available in result message
        shell_type=message_data.get("shell_used", "bash"),
        run_as_user=None,  # Not available in result message
        requested_by="system",  # Fallback value
        execution_id=execution_id,
        status="completed" if message_data.get("success", False) else "failed",
        started_at=datetime.now(timezone.utc),
        completed_at=datetime.now(timezone.utc),
        exit_code=message_data.get("exit_code"),
        stdout_output=message_data.get("stdout", ""),
        stderr_output=message_data.get("stderr", ""),
        error_message=message_data.get("error"),
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    db.add(execution_log)
    return execution_log


_MAX_AUDIT_OUTPUT = 8 * 1024  # 8 KiB per stream


def _truncate_audit_output(s):
    """Truncate one output stream for the audit log entry."""
    if not s:
        return s
    if len(s) <= _MAX_AUDIT_OUTPUT:
        return s
    return (
        s[:_MAX_AUDIT_OUTPUT]
        + f"\n... (truncated; {len(s) - _MAX_AUDIT_OUTPUT} bytes elided)"
    )


def _audit_script_result(db: Session, host, execution_log, execution_id, message_data):
    """Log the script execution result to the audit log.

    Uses ActionType.EXECUTE (Phase 8.4 requirement) and includes stdout/stderr
    in the details JSON so the audit log carries the full execution record.
    Output is truncated to 8 KiB per stream to keep entries readable in the
    UI; the full payload remains in ScriptExecutionLog.{stdout,stderr}_output.
    """
    script_status = "completed" if message_data.get("success", False) else "failed"
    AuditService.log(
        db=db,
        action_type=ActionType.EXECUTE,
        entity_type=EntityType.SCRIPT,
        entity_id=str(execution_log.id),
        entity_name=message_data.get("script_name", "Unknown"),
        description=_("Script execution {status} on agent {hostname}").format(
            status=script_status, hostname=host.fqdn
        ),
        result=(
            Result.SUCCESS if message_data.get("success", False) else Result.FAILURE
        ),
        details={
            "execution_id": execution_id,
            "script_name": message_data.get("script_name"),
            "exit_code": message_data.get("exit_code"),
            "execution_time": message_data.get("execution_time"),
            "shell_used": message_data.get("shell_used"),
            "host_id": str(host.id),
            "hostname": host.fqdn,
            "timed_out": message_data.get("timeout", False),
            "stdout": _truncate_audit_output(message_data.get("stdout", "")),
            "stderr": _truncate_audit_output(message_data.get("stderr", "")),
        },
        error_message=message_data.get("error"),
    )


async def _store_script_execution_result(db: Session, connection, message_data):
    """Validate and persist one script execution result."""
    execution_id = message_data.get("execution_id")
    execution_uuid = message_data.get("execution_uuid")

    if not execution_id:
        debug_logger.error("No execution_id provided in script execution result")
        return {
            "message_type": "error",
            "error_type": "missing_execution_id",
            "message": _("Execution ID is required"),
            "data": {},
        }

    # Check for duplicate execution UUID to prevent duplicate processing
    error = _duplicate_execution_error(db, execution_uuid)
    if error is not None:
        return error

    host, error = _find_script_result_host(db, connection, message_data)
    if error is not None:
        return error

    execution_log = _store_execution_log(db, host, execution_id, message_data)
    if execution_log is None:
        return {
            "message_type": "error",
            "error_type": "execution_not_found",
            "data": {},
        }

    db.commit()

    debug_logger.info(
        "Successfully stored script execution result for host %s (execution_id: %s)",
        host.fqdn,
        execution_id,
    )

    # Log script execution result.
    _audit_script_result(db, host, execution_log, execution_id, message_data)

    return {
        "message_type": "script_execution_result_stored",
        "execution_log_id": execution_log.id,
        "host_id": host.id,
    }


async def handle_script_execution_result(  # NOSONAR
    db: Session, connection, message_data: dict
):
    """Handle script execution result from agent."""
    from backend.utils.host_validation import validate_host_id

    # Check for host_id in message data (agent-provided)
    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
        return _host_not_registered_error()

    debug_logger.info(
        "Processing script execution result from %s", message_data.get("hostname")
    )

    try:
        return await _store_script_execution_result(db, connection, message_data)

    except Exception as e:
        debug_logger.exception("Error storing script execution result: %s", e)
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to store script execution result"),
            "data": {},
        }


_BOOT_UNLOCK_METHODS = {
    "luks",
    "filevault",
    "bitlocker",
    "geli",
    "softraid_crypto",
    "cgd",
}


def _record_boot_unlock(host, report) -> None:
    """Keep whether a reboot stops at a disk passphrase prompt.  An agent
    that says nothing (older) or cannot tell leaves it unknown."""
    if not isinstance(report, dict) or not isinstance(report.get("required"), bool):
        return
    method = report.get("method")
    host.boot_unlock_required = report["required"]
    host.boot_unlock_method = (
        method if report["required"] and method in _BOOT_UNLOCK_METHODS else None
    )
    host.boot_unlock_checked_at = datetime.now(timezone.utc).replace(tzinfo=None)


def _find_reboot_status_host(db: Session, connection, hostname):
    """The reporting host, ``(host, hostname)``: the connection's own (28.5:
    never a host the message names -- the body's hostname and
    ``_connection_info`` are the agent's word)."""
    host_id = getattr(connection, "host_id", None)
    name = getattr(connection, "hostname", None)
    if host_id:
        host = db.query(Host).filter(Host.id == host_id).first()
    elif name:
        host = db.query(Host).filter(Host.fqdn == name).first()
    else:
        host = None
    return host, (host.fqdn if host is not None else hostname)


async def handle_reboot_status_update(  # NOSONAR
    db: Session, connection, message_data: dict
):
    """Handle reboot status update from an agent."""
    from backend.utils.host_validation import validate_host_id

    # Check for host_id in message data (agent-provided)
    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    try:
        hostname = message_data.get("hostname")
        reboot_required = message_data.get("reboot_required", False)
        reboot_reason = message_data.get("reboot_required_reason")
        reboot_reason = str(reboot_reason)[:255] if reboot_reason else None

        # Try to find the host by hostname or by host_id from connection info
        host, hostname = _find_reboot_status_host(db, connection, hostname)

        if not host:
            debug_logger.error(
                "Host not found for reboot status update: hostname=%s", hostname
            )
            return {
                "message_type": "error",
                "error_type": "host_not_found",
                "message": _("Host not found for reboot status update"),
                "data": {},
            }

        debug_logger.info("Processing reboot status update from %s", hostname)

        # Protect WSL enablement pending reboot flag from being overwritten
        # If the host has reboot_required=True with reason "WSL feature enablement pending",
        # don't allow the agent to clear it until the reboot actually happens
        # (which will be detected by the agent after reboot)
        protected_reasons = ["WSL feature enablement pending"]
        current_reason = host.reboot_required_reason or ""

        if (
            host.reboot_required
            and current_reason in protected_reasons
            and not reboot_required
        ):
            debug_logger.info(
                "Preserving protected reboot_required flag for host %s (reason: %s)",
                hostname,
                current_reason,
            )
            # Don't update - preserve the protected state
            return {
                "message_type": "reboot_status_preserved",
                "host_id": host.id,
                "reboot_required": host.reboot_required,
                "reason": current_reason,
            }

        _record_boot_unlock(host, message_data.get("boot_unlock"))

        # Update the reboot status
        host.reboot_required = reboot_required
        host.reboot_required_updated_at = datetime.now(timezone.utc).replace(
            tzinfo=None
        )

        # Set or clear the reason based on reboot_required status
        if reboot_required and reboot_reason:
            host.reboot_required_reason = reboot_reason
        elif not reboot_required:
            host.reboot_required_reason = None

        db.commit()

        debug_logger.info(
            "Successfully updated reboot status for host %s: "
            "reboot_required=%s, reason=%s",
            hostname,
            reboot_required,
            reboot_reason,
        )

        return {
            "message_type": "reboot_status_updated",
            "host_id": host.id,
            "reboot_required": reboot_required,
            "reason": reboot_reason,
        }

    except Exception as e:
        debug_logger.exception("Error updating reboot status: %s", e)
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to update reboot status"),
            "data": {},
        }


def _parse_agent_time(value):
    """Parse an agent ISO timestamp (``Z`` suffix allowed), or None."""
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", TIMEZONE_UTC_SUFFIX))


def _build_host_certificate(host, cert_data: dict, collected_at):
    """Build a certificate record from one reported certificate."""
    # Parse dates
    not_before = _parse_agent_time(cert_data.get("not_before"))
    not_after = _parse_agent_time(cert_data.get("not_after"))
    collected_at_dt = _parse_agent_time(collected_at)

    # Create certificate record
    return HostCertificate(
        host_id=host.id,
        file_path=cert_data.get("file_path", ""),
        certificate_name=cert_data.get("certificate_name"),
        subject=cert_data.get("subject"),
        issuer=cert_data.get("issuer"),
        not_before=not_before,
        not_after=not_after,
        serial_number=cert_data.get("serial_number"),
        fingerprint_sha256=cert_data.get("fingerprint_sha256"),
        is_ca=cert_data.get("is_ca", False),
        key_usage=cert_data.get("key_usage"),
        collected_at=collected_at_dt or datetime.now(timezone.utc),
    )


def _find_connection_host(db: Session, connection):
    """The reporting host: the connection's host id, else its host name --
    never a host id the message body names (28.5)."""
    host_id = getattr(connection, "host_id", None)
    if host_id:
        return db.query(Host).filter(Host.id == host_id).first()
    if getattr(connection, "hostname", None):
        return db.query(Host).filter(Host.fqdn == connection.hostname).first()
    return None


async def handle_host_certificates_update(  # NOSONAR
    db: Session, connection, message_data: dict
):
    """Handle host certificates update message from agent."""
    from backend.utils.host_validation import validate_host_id

    try:
        # Check for host_id in message data (agent-provided)
        agent_host_id = message_data.get("host_id")
        if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
            return {
                "message_type": "error",
                "error_type": "host_not_registered",
                "message": error_host_not_registered(),
                "data": {},
            }

        # Find the host by hostname or other connection attributes
        host = _find_connection_host(db, connection)

        if not host:
            debug_logger.warning(
                "Could not identify host for certificates update from connection %s",
                getattr(connection, "hostname", "unknown"),
            )
            return {
                "message_type": "error",
                "error_type": "host_identification_failed",
                "message": _("Could not identify host"),
                "data": {},
            }

        # Get certificates data from message
        certificates_data = message_data.get("certificates", [])
        collected_at = message_data.get("collected_at")

        debug_logger.info(
            "Processing %d certificates for host %s (%s)",
            len(certificates_data),
            host.fqdn,
            host.id,
        )

        # Clear existing certificates for this host
        db.query(HostCertificate).filter(HostCertificate.host_id == host.id).delete()

        # Process and store new certificates
        certificates_processed = 0
        for cert_data in certificates_data:
            try:
                db.add(_build_host_certificate(host, cert_data, collected_at))
                certificates_processed += 1

            except Exception as e:
                debug_logger.warning(
                    "Failed to process certificate %s for host %s: %s",
                    cert_data.get("file_path", "unknown"),
                    host.fqdn,
                    e,
                )
                continue

        # Commit all changes
        db.commit()

        debug_logger.info(
            "Successfully stored %d certificates for host %s",
            certificates_processed,
            host.fqdn,
        )

        return {
            "message_type": "certificates_update_ack",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "processed",
            "certificates_stored": certificates_processed,
        }

    except Exception as e:
        debug_logger.exception(
            "Error processing certificates update from %s: %s",
            getattr(connection, "hostname", "unknown"),
            e,
        )
        db.rollback()

        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to process certificates update"),
            "data": {},
        }


async def handle_host_role_data_update(db: Session, connection, message_data: dict):
    """Handle host role data update message from agent."""
    from backend.utils.host_validation import validate_host_id

    try:
        # Check for host_id in message data (agent-provided)
        agent_host_id = message_data.get("host_id")
        if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
            return {
                "message_type": "error",
                "error_type": "host_not_registered",
                "message": error_host_not_registered(),
                "data": {},
            }

        # Find the host by hostname or other connection attributes
        host = _find_connection_host(db, connection)

        if not host:
            debug_logger.warning(
                "Could not identify host for role data update from connection %s",
                getattr(connection, "hostname", "unknown"),
            )
            return {
                "message_type": "error",
                "error_type": "host_identification_failed",
                "message": _("Could not identify host"),
                "data": {},
            }

        # Get role data from message
        roles_data = message_data.get("roles", [])
        collection_timestamp = message_data.get("collection_timestamp")

        debug_logger.info(
            "Processing %d server roles for host %s (%s)",
            len(roles_data),
            host.fqdn,
            host.id,
        )

        # Clear existing roles for this host
        db.query(HostRole).filter(HostRole.host_id == host.id).delete()

        # Process and store new roles
        roles_processed = 0
        for role_data in roles_data:
            try:
                # Parse collection timestamp
                detected_at = None
                if collection_timestamp:
                    detected_at = datetime.fromisoformat(
                        collection_timestamp.replace("Z", TIMEZONE_UTC_SUFFIX)
                    )

                # Create role record
                role = HostRole(
                    host_id=host.id,
                    role=role_data.get("role", ""),
                    package_name=role_data.get("package_name", ""),
                    package_version=role_data.get("package_version"),
                    service_name=role_data.get("service_name"),
                    service_status=role_data.get("service_status"),
                    is_active=role_data.get("is_active", False),
                    detected_at=detected_at or datetime.now(timezone.utc),
                )

                db.add(role)
                roles_processed += 1

            except Exception as e:
                debug_logger.warning(
                    "Failed to process role %s for host %s: %s",
                    role_data.get("role", "unknown"),
                    host.fqdn,
                    e,
                )
                continue

        # Commit all changes
        db.commit()

        debug_logger.info(
            "Successfully stored %d server roles for host %s",
            roles_processed,
            host.fqdn,
        )

        return {
            "message_type": "role_data_update_ack",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "processed",
            "roles_stored": roles_processed,
        }

    except Exception as e:
        debug_logger.exception(
            "Error processing role data update from %s: %s",
            getattr(connection, "hostname", "unknown"),
            e,
        )
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to process role data update"),
            "data": {},
        }
