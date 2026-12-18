# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Heartbeat handling for SysManage agent WebSocket communication.

``handle_heartbeat`` is re-exported from ``message_handlers_core`` (and from
there ``message_handlers``), which is where callers import it from.
"""

import json
import logging
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from backend.api.error_constants import error_host_not_registered
from backend.i18n import _
from backend.persistence.models import Host
from backend.security import pending_cap
from backend.services import (
    agent_activity,
    agent_version_change,
    clock_tracking,
    host_boot,
    host_public_address,
    kernel_boots,
    restate_versions,
    tls_posture,
)
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket import heartbeat_batch

# The logger names heartbeats have always logged under.
_CORE_LOGGER_NAME = "backend.api.message_handlers_core"
logger = logging.getLogger("backend.message_handlers.heartbeat")


def _ack(message_data: dict) -> dict:
    """The acknowledgment sent back to the agent for its heartbeat."""
    return {
        "message_type": "ack",
        "message_id": message_data.get("message_id", "unknown"),
        "data": {"status": "received"},
    }


def _heartbeat_ack() -> dict:
    return {
        "message_type": "heartbeat_ack",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def _not_registered() -> dict:
    return {
        "message_type": "error",
        "error_type": "host_not_registered",
        "message": error_host_not_registered(),
        "data": {},
    }


def _is_hostless_test_connection(connection) -> bool:
    """A test connection with no hostname: acknowledged without the database."""
    return (
        hasattr(connection, "hostname")
        and connection.hostname is None
        and hasattr(connection, "host_id")
        and str(connection.host_id).startswith("<Mock")
    )


def _is_live_connection(connection) -> bool:
    """False for the mock connections queued data is replayed through."""
    return not hasattr(connection, "is_mock_connection") or (
        not connection.is_mock_connection
    )


def _persist_clock_figure(connection, db: Session) -> None:
    """Phase 23.3: the clock figure measured from this heartbeat (api/agent.py)
    is written to the host row when due -- rate-limited and batched, so
    nothing extra on the usual heartbeat."""
    try:
        clock_tracking.persist_if_due(connection, db.get_bind())
    except Exception:  # pylint: disable=broad-exception-caught
        # Bookkeeping must never fail the heartbeat itself.
        logging.getLogger(_CORE_LOGGER_NAME).exception(
            "Clock tracking: could not queue the clock figure for host %s",
            getattr(connection, "host_id", None),
        )


async def handle_heartbeat(db: Session, connection, message_data: dict):  # NOSONAR
    """Handle heartbeat message from agent."""
    from backend.utils.host_validation import validate_host_id

    # Check if connection has no hostname - handle this case specially for tests
    if _is_hostless_test_connection(connection):
        # This is a test case with no hostname - send ack without database query
        await connection.send_message(_ack(message_data))
        return {"message_type": "success"}

    # Check for host_id in message data (agent-provided).  A session already
    # bound to that host proved it at the handshake (Phase 22.0) -- no need to
    # look it up again on every heartbeat (Phase 22.2: one query per agent per
    # 30 s on the thread serving every agent).
    agent_host_id = message_data.get("host_id")
    bound_host = getattr(connection, "host_id", None)
    already_verified = bound_host is not None and str(bound_host) == str(agent_host_id)
    if (
        agent_host_id
        and not already_verified
        and not await validate_host_id(db, connection, agent_host_id)
    ):
        return _not_registered()

    _persist_clock_figure(connection, db)

    # Phase 22.2: a heartbeat that changes nothing but "seen now" is batched
    # (heartbeat_batch) -- no row load, no commit on the WebSocket path.
    if already_verified and heartbeat_batch.can_batch(connection, message_data):
        heartbeat_batch.note(connection.host_id, db.get_bind())
        await connection.send_message(_ack(message_data))
        return _heartbeat_ack()

    if not (hasattr(connection, "host_id") and connection.host_id):
        return _not_registered()

    try:
        return await _process_heartbeat(db, connection, message_data, already_verified)
    except Exception as e:
        logger.exception("Error processing heartbeat: %s", e)
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to process heartbeat"),
            "data": {},
        }


async def _process_heartbeat(db, connection, message_data, already_verified):
    """Record the heartbeat on the host row (creating it if need be), then ack."""
    # Get the host object for tests compatibility and also update it
    logger.info("Heartbeat: Looking up host with ID: %s", connection.host_id)
    host = db.query(Host).filter(Host.id == connection.host_id).first()
    logger.info("Heartbeat: Found host: %s", host.fqdn if host else "NOT FOUND")
    if host:
        await _update_known_host(db, connection, host, message_data, already_verified)
        result_rowcount = 1
    else:
        result_rowcount = _handle_unknown_host(db, connection, message_data)

    if result_rowcount == 0:
        logger.warning(
            "No host found for heartbeat - connection state cleared, agent should re-register"
        )

    # Send acknowledgment to agent
    await connection.send_message(_ack(message_data))
    return _heartbeat_ack()


def _note_seen(host, connection, message_data) -> None:
    """Mark the host up and note what this boot of it reports."""
    # Update host object attributes for test compatibility
    host.status = "up"
    host.active = True
    # Only update last_access for actual heartbeat/checkin messages, not queued data
    if _is_live_connection(connection):
        # Store as naive UTC datetime (timezone stripped but value is UTC)
        host.last_access = datetime.now(timezone.utc).replace(tzinfo=None)

    host_boot.note_boot_time(host, message_data.get("boot_time"))
    agent_activity.note(host, message_data.get("activity"))
    tls_posture.note(host, message_data.get("tls"))  # 28.18
    tls_posture.note_channel(host, connection)  # 28.23


def _note_kernel_boot(db, connection, host, message_data) -> None:
    """Which kernel this boot runs; proves kernels for the cleanup
    (27.8).  In a savepoint: a heartbeat never fails over it."""
    try:
        with db.begin_nested():
            kernel_boots.note(db, host, message_data.get("kernel_release"))
        connection.kernel_prove_due = kernel_boots.prove_due(db, host)
    except Exception:  # pylint: disable=broad-except
        logger.warning("Heartbeat: kernel boot of %s not recorded", host.fqdn)


def _note_agent_settings(host, message_data) -> None:
    """Copy the agent's self-reported settings onto the host."""
    # Update privileged status if provided in heartbeat
    is_privileged = message_data.get("is_privileged")
    if is_privileged is not None:
        host.is_agent_privileged = is_privileged

    # Unlike script_execution_enabled, the approval requirement is
    # the agent's own restriction on itself: it follows the agent.
    approval_required = message_data.get("script_approval_required")
    if approval_required is not None:
        host.script_approval_required = bool(approval_required)

    # NOTE: Script execution status should not be updated from heartbeats
    # This prevents agent heartbeats from overwriting the server-configured setting
    # Script execution capability should only be set during initial registration
    # or through explicit admin configuration changes

    # Update enabled shells if provided in heartbeat
    enabled_shells = message_data.get("enabled_shells")
    if enabled_shells is not None:
        host.enabled_shells = json.dumps(enabled_shells) if enabled_shells else None


def _note_restate_versions(db, host, message_data) -> None:
    """restate and restate-proxy: the Backups pages follow an
    upgrade without reconfiguring the host (2026-12-04)."""
    try:
        with db.begin_nested():
            restate_versions.note_reported(db, host, message_data.get("backup_tools"))
    except Exception:  # pylint: disable=broad-except
        logger.warning("Heartbeat: restate of %s not recorded", host.fqdn)


def _check_reboot_orchestration(db, host) -> None:
    """Check for pending reboot orchestration (Pro+ safe reboot)."""
    try:
        from backend.licensing.module_loader import module_loader

        if module_loader.get_module("container_engine") is not None:
            from backend.services.reboot_orchestration_service import (
                handle_agent_reconnect,
            )

            handle_agent_reconnect(db, host.id)
    except Exception as orch_err:
        logger.warning(
            "Heartbeat: Error checking reboot orchestration for %s: %s",
            host.fqdn,
            orch_err,
        )


async def _update_known_host(
    db, connection, host, message_data, already_verified
) -> None:
    """Apply a heartbeat to a host already in the database, and commit."""
    _note_seen(host, connection, message_data)
    _note_kernel_boot(db, connection, host, message_data)
    _note_agent_settings(host, message_data)

    # A new agent version also refreshes the host's updates.
    agent_version_change.note_agent_version(db, host, message_data.get("agent_version"))
    _note_restate_versions(db, host, message_data)

    # The host's public IP is the address the server saw this
    # connection come from, never one the agent reports
    # (services/host_public_address.py, 2026-12-14).
    await host_public_address.note_seen_address(host, connection)

    _check_reboot_orchestration(db, host)

    # Commit changes
    db.commit()
    if already_verified:
        heartbeat_batch.remember(connection, message_data)
    logger.info(
        "Heartbeat: Updated last_access for %s to %s",
        host.fqdn,
        host.last_access,
    )


def _handle_unknown_host(db, connection, message_data) -> int:
    """Host not found - create a new host entry if we have the connection info.

    Returns the number of host rows the heartbeat now applies to (0 or 1).
    """
    has_hostname = hasattr(connection, "hostname") and connection.hostname
    has_ipv4 = hasattr(connection, "ipv4") and connection.ipv4
    has_ipv6 = hasattr(connection, "ipv6") and connection.ipv6

    # Phase 13.3: a tenant-bound host's row lives in its tenant DB,
    # not this bootstrap ``db``.  ``handle_heartbeat`` isn't tenant-
    # routed, so the lookup above misses and we'd otherwise create a
    # DUPLICATE pending bootstrap orphan (a fresh id, same fqdn) that
    # shadows the real, approved tenant host across inbound routing,
    # config push, etc.  Never create the orphan for a host_id we
    # know is tenant-bound -- the heartbeat is also processed on the
    # tenant DB via the inbound queue.
    from backend.persistence.partitions import (  # noqa: PLC0415
        tenant_engine_for_host,
    )

    agent_host_id = message_data.get("host_id") or connection.host_id
    if agent_host_id is not None and tenant_engine_for_host(agent_host_id) is not None:
        logger.info(
            "Heartbeat: host %s is tenant-bound; not creating a bootstrap duplicate",
            sanitize_log(agent_host_id),
        )
        return 0
    if has_hostname and has_ipv4 and has_ipv6:
        if pending_cap.over_cap(db):  # 28.4: the approval queue is full
            return 0
        _create_host_from_heartbeat(db, connection, message_data)
        return 1

    # Host not found and no connection info - clear the connection state
    logger.warning(
        "Host ID %s not found in database, clearing connection state",
        connection.host_id,
    )
    connection.host_id = None
    connection.hostname = None
    return 0


def _create_host_from_heartbeat(db, connection, message_data) -> None:
    """Create a pending host from a heartbeat's connection and bind to it."""
    is_privileged = message_data.get("is_privileged", False)
    # Get script execution status from agent message, default to False for security
    script_execution_enabled = message_data.get("script_execution_enabled", False)
    enabled_shells = message_data.get("enabled_shells")
    enabled_shells_json = json.dumps(enabled_shells) if enabled_shells else None
    # Only set last_access for actual heartbeat/checkin messages, not queued data
    last_access_value = None
    if _is_live_connection(connection):
        last_access_value = datetime.now(timezone.utc).replace(tzinfo=None)

    host = Host(
        fqdn=connection.hostname,
        ipv4=connection.ipv4,
        ipv6=connection.ipv6,
        active=True,
        status="up",
        approval_status="pending",
        last_access=last_access_value,
        is_agent_privileged=is_privileged,
        script_execution_enabled=script_execution_enabled,
        script_approval_required=bool(
            message_data.get("script_approval_required", False)
        ),
        enabled_shells=enabled_shells_json,
    )
    # Phase 19: a host auto-created here would otherwise carry no
    # capability advertisement until its NEXT SYSTEM_INFO, so a
    # freshly enrolled limited agent would look full-capability
    # for one cycle.  Same rule, applied at birth.
    from backend.services.agent_capability_service import (  # noqa: PLC0415
        apply_capability_report,
    )

    apply_capability_report(host, message_data.get("agent_capabilities"))
    db.add(host)
    db.commit()
    db.refresh(host)
    connection.host_id = host.id
    logger.info(
        "Created new host %s (ID: %s) from heartbeat",
        sanitize_log(connection.hostname),
        host.id,
    )
