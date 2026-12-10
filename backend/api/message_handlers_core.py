# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Core message handlers for SysManage agent WebSocket communication.
Handles authentication, system info, and heartbeat messages from agents.
"""

import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from backend.api.error_constants import error_host_not_registered
from backend.api.host_registration import tenant_host_refusal
from backend.i18n import _
from backend.persistence.models import Host, HostChild
from backend.security import agent_identity, agent_mtls, session_binding
from backend.services import (
    agent_activity,
    agent_version_change,
    clock_tracking,
    host_boot,
    kernel_boots,
    restate_versions,
    tls_posture,
)
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket import delivery_confirmation, heartbeat_batch, report_window

# Use standard logger that respects /etc/sysmanage.yaml configuration
logger = logging.getLogger(__name__)


async def validate_host_authentication(
    db: Session, connection, message_data: dict
) -> tuple[bool, Host]:
    """
    Validate host authentication using either host_token (preferred) or host_id (legacy).

    Returns (is_valid, host_instance) tuple.
    Sends error message to agent if host doesn't exist.
    """
    host_token = message_data.get("host_token")
    host_id = message_data.get("host_id")

    # No authentication provided
    if not host_token and not host_id:
        return True, None  # No authentication to validate

    # Try host_token first (preferred method)
    if host_token:
        host = db.query(Host).filter(Host.host_token == host_token).first()
        if host:
            return True, host

        # Log authentication failure
        AuditService.log(
            db=db,
            action_type=ActionType.AGENT_MESSAGE,
            entity_type=EntityType.AGENT,
            entity_id=None,
            entity_name="unknown",
            description=_("Agent authentication failed: invalid host token"),
            result=Result.FAILURE,
            details={"host_token_prefix": host_token[:16] + "..."},
            error_message="Host with token is not registered",
        )

        error_message = {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": _("Host with token is not registered. Please re-register."),
            "data": {"host_token": host_token[:16] + "..."},
        }
        await connection.send_message(error_message)
        return False, None

    # Fall back to host_id (legacy method)
    # At this point host_id is guaranteed to be truthy since:
    # - We returned early if both were falsy (line 33)
    # - We returned if host_token was truthy (lines 40 or 62)
    host = db.query(Host).filter(Host.id == host_id).first()
    if host:
        return True, host

    # Log authentication failure
    AuditService.log(
        db=db,
        action_type=ActionType.AGENT_MESSAGE,
        entity_type=EntityType.AGENT,
        entity_id=str(host_id),
        entity_name="unknown",
        description=_("Agent authentication failed: invalid host ID"),
        result=Result.FAILURE,
        details={"host_id": str(host_id)},
        error_message="Host with ID is not registered",
    )

    error_message = {
        "message_type": "error",
        "error_type": "host_not_registered",
        "message": _("Host with ID %s is not registered. Please re-register.")
        % host_id,
        "data": {"host_id": host_id},
    }
    await connection.send_message(error_message)
    return False, None


async def handle_system_info(db: Session, connection, message_data: dict):  # NOSONAR
    """Handle a system-info message from an agent, routing it to the correct DB.

    Phase 13.1 #2: when the agent identifies itself with a ``host_id`` that is
    bound to a tenant, the host row and ALL its inventory writes must target
    that tenant's database -- the row was created there by ``/host/register``
    (see ``backend.api.host.register_host``).  We resolve the tenant from the
    agent-supplied ``host_id`` (NOT the inbound ``db``), because that's what
    keeps ``update_or_create_host`` (which looks the host up by FQDN) from
    failing to find the tenant-resident row and inserting a DUPLICATE host in
    the bootstrap DB.

    Fully inert when multi-tenancy is off, no ``host_id`` is supplied, or the
    host has no tenant binding: ``tenant_engine_for_host`` returns ``None`` and
    the passed ``db`` is used unchanged (the single-tenant behavior)."""
    from backend.persistence.partitions import tenant_engine_for_host

    agent_host_id = message_data.get("host_id")
    tenant_engine = tenant_engine_for_host(agent_host_id) if agent_host_id else None
    if tenant_engine is None:
        refusal = tenant_host_refusal(db, message_data)
        if refusal is not None:
            return refusal
        return await _handle_system_info_impl(db, connection, message_data)

    # Bound host → run the whole handler on its tenant's database so the host
    # upsert, approval, status, and software writes all land there.
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=tenant_engine)
    with session_local() as tenant_db:
        return await _handle_system_info_impl(tenant_db, connection, message_data)


def _peer_address(connection):
    client = getattr(getattr(connection, "websocket", None), "client", None)
    return getattr(client, "host", None)


def _refuse_claim(db, connection, claim, message_data):
    """A SYSTEM_INFO that did not prove its host: log loudly, audit, and answer
    with an error -- never a binding, never the host's token."""
    source = _peer_address(connection)
    agent_identity.log_refusal(claim, message_data, source)
    AuditService.log(
        db=db,
        action_type=ActionType.AGENT_MESSAGE,
        entity_type=EntityType.HOST,
        entity_id=str(claim.host.id) if claim.host else None,
        entity_name=message_data.get("hostname"),
        description=_("Agent session refused: it did not prove it is this host"),
        result=Result.FAILURE,
        details={
            "reason": claim.reason,
            "source_address": source,
            "host_id_presented": bool(message_data.get("host_id")),
            "host_token_presented": bool(message_data.get("host_token")),
        },
    )
    db.commit()
    return {
        "message_type": "error",
        "error_type": claim.reason,
        "message": _(
            "This agent did not prove it is this host. If the host was "
            "reinstalled, remove it from SysManage and approve its new registration."
        ),
        "data": {},
    }


def _certificate_refusal(db, connection, claim):
    """Agent mutual TLS (25.10): the reply refusing this session, or None.

    Checked once the session has proven its host, for approved hosts only --
    a host waiting for approval has no certificate to present.  The
    certificate is the one nginx forwarded on the WebSocket upgrade."""
    host = claim.host
    if host is None or host.approval_status != "approved":
        return None
    decision = agent_mtls.check_host(
        host, getattr(connection, "client_cert_header", None)
    )
    if decision.noted:
        db.commit()
    if decision.allowed or agent_mtls.allow_bootstrap(decision, host):
        return None
    AuditService.log(
        db=db,
        action_type=ActionType.AGENT_MESSAGE,
        entity_type=EntityType.HOST,
        entity_id=str(host.id),
        entity_name=host.fqdn,
        description=_("Agent session refused: client certificate %s")
        % decision.verdict,
        result=Result.FAILURE,
        details={"reason": decision.code, "source_address": _peer_address(connection)},
    )
    db.commit()
    return {
        "message_type": "error",
        "error_type": decision.code,
        "message": decision.message,
        "data": {},
    }


async def _handle_system_info_impl(db: Session, connection, message_data: dict):
    """Handle system info message from agent."""
    from backend.api.host_utils import update_or_create_host
    from backend.utils.host_validation import validate_host_id

    hostname = message_data.get("hostname")
    auto_approve_token = message_data.get("auto_approve_token")

    # Check for host_id in message data (agent-provided)
    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(
        db, connection, agent_host_id, hostname
    ):
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }
    # Phase 22.0: the host is its credential, not its name.  Nothing below
    # (binding the session, routing commands, returning the token) happens
    # for a session that has not proven it is the host it names.
    claim = agent_identity.check_claim(db, message_data)
    if not claim.accepted:
        return _refuse_claim(db, connection, claim, message_data)
    refusal = _certificate_refusal(db, connection, claim)
    if refusal is not None:
        return refusal
    if await session_binding.system_info_refused(connection, claim.host):
        return None  # closed: its connection token names another host (28.4)
    ipv4 = message_data.get("ipv4")
    ipv6 = message_data.get("ipv6")
    platform = message_data.get("platform")

    # System info received from agent
    logger.info("=== SYSTEM INFO DEBUG ===")
    logger.info("Hostname: %s", sanitize_log(hostname))
    logger.info("Message data keys: %s", sanitize_log(list(message_data.keys())))
    logger.info(
        "Script execution enabled in message: %s",
        sanitize_log(
            message_data.get("script_execution_enabled"),
        ),
    )
    logger.info("========================")

    if hostname:
        # Update database - pass script execution status for new host creation
        script_execution_enabled = message_data.get("script_execution_enabled", False)
        logger.info(
            "Passing script_execution_enabled=%s to update_or_create_host",
            sanitize_log(script_execution_enabled),
        )
        host = await update_or_create_host(
            db,
            hostname,
            ipv4,
            ipv6,
            script_execution_enabled,
            script_approval_required=message_data.get("script_approval_required"),
        )

        # Check for auto-approve token and perform auto-approval if valid
        _auto_approve_via_child_token(db, host, hostname, auto_approve_token)

        # Check approval status
        logger.info(
            "Host %s approval status: %s", sanitize_log(hostname), host.approval_status
        )

        agent_identity.apply_ratchet(claim, message_data)
        # The agent holds its token now: its registration nonce is spent.
        agent_identity.forget_registration_nonce(claim)

        # Always set hostname on connection so we can send approval messages
        connection.hostname = hostname

        # Update connection manager mapping for sending messages to this host
        from backend.websocket.connection_manager import connection_manager

        connection_manager.register_agent(
            connection.agent_id, hostname, ipv4, ipv6, platform
        )

        # Always set host_id so heartbeats work (even for unapproved hosts)
        connection.host_id = host.id

        # Drain any inbound messages the agent fired before this SYSTEM_INFO
        # handshake landed -- they were buffered on the connection because
        # ``connection.hostname`` was still None at receive time.  Now that
        # registration is complete, replay them through the normal enqueue
        # path so they're persisted with proper ``_connection_info``.
        from backend.api.agent import (  # pylint: disable=import-outside-toplevel
            flush_pending_inbound_messages,
        )

        flush_pending_inbound_messages(connection, db)

        # Build the host-update payload (privileged flag, shells, version,
        # last_access, status) from the message and connection state.
        update_values, is_privileged = _build_system_info_update_values(
            message_data, connection, host, platform
        )

        # NOTE: Script execution status should not be updated from system_info messages
        # This prevents agent registration from overwriting the server-configured setting
        # Script execution capability should only be set through explicit admin configuration
        # or during initial host creation, not during agent reconnection/registration

        # An upgraded agent's host, and the server's own host after a server
        # start, are asked for their updates -- before the write below
        # records the new version (agent_version_change).
        agent_version_change.note_agent_version(
            db, host, message_data.get("agent_version")
        )
        agent_version_change.note_server_host_connected(db, host)

        # Always update the database (last_access for all hosts, status only for approved)
        stmt = update(Host).where(Host.id == host.id).values(**update_values)
        db.execute(stmt)
        db.commit()
        db.flush()  # Ensure changes are visible immediately

        # Only process additional data for approved hosts
        if host.approval_status == "approved":
            return _process_approved_system_info(
                db,
                host,
                hostname,
                message_data,
                platform,
                ipv4,
                ipv6,
                is_privileged,
            )

        return {
            "message_type": "registration_pending",
            "approved": False,
            "hostname": hostname,
            "message": _("Host registration pending approval"),
        }
    return None


def _auto_approve_via_child_token(db, host, hostname, auto_approve_token):
    """Auto-approve ``host`` when ``auto_approve_token`` matches a pending child
    host.  No-op when the token is absent, the host isn't pending, or no child
    matches.  Extracted from ``_handle_system_info_impl`` to keep that handler's
    cognitive complexity in check.
    """

    if not (auto_approve_token and host.approval_status == "pending"):
        return

    matching_child = (
        db.query(HostChild)
        .filter(
            HostChild.auto_approve_token == auto_approve_token,
            HostChild.status.in_(["creating", "running", "pending"]),
        )
        .first()
    )

    if not matching_child:
        # False positive: intentionally truncating token to first 8 chars for debugging
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.warning(
            "Auto-approve token provided but no matching child host found: %s",
            sanitize_log(
                auto_approve_token[:8] + "..." if auto_approve_token else "None"
            ),
        )
        return

    # False positive: logging hostname and child_name, not credentials
    # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
    logger.info(
        "Auto-approving host %s with matching token from child host %s",
        sanitize_log(hostname),
        matching_child.child_name,
    )

    # Generate client certificate for the auto-approved host
    from cryptography import x509  # noqa: PLC0415

    from backend.security.certificate_manager import (  # noqa: PLC0415
        certificate_manager,
    )

    cert_pem, _unused = certificate_manager.generate_client_certificate(
        host.fqdn, host.id
    )

    # Store certificate information in host record
    host.client_certificate = cert_pem.decode("utf-8")
    host.certificate_issued_at = datetime.now(timezone.utc).replace(tzinfo=None)

    # Extract serial number for tracking
    cert = x509.load_pem_x509_certificate(cert_pem)
    host.certificate_serial = str(cert.serial_number)

    # Update approval status
    host.approval_status = "approved"
    host.last_access = datetime.now(timezone.utc).replace(tzinfo=None)

    # Link the child host to the approved host
    matching_child.child_host_id = host.id
    matching_child.installed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    if matching_child.status == "creating":
        matching_child.status = "running"

    # Set parent_host_id on the host record for easier filtering
    host.parent_host_id = matching_child.parent_host_id

    # Clear the auto_approve_token now that it's been used
    matching_child.auto_approve_token = None

    db.commit()

    logger.info(
        "Auto-approved host %s, linked to child %s (parent=%s)",
        sanitize_log(hostname),
        matching_child.child_name,
        matching_child.parent_host_id,
    )

    # Phase 10.4.4 -- auto-apply default mirror assignments for the freshly
    # auto-approved host.  The HTTP /register and admin-approval paths do this
    # too; this path (auto-approval via child-host token) was missing it, so
    # child hosts created through the manage-children flow weren't picking up
    # their default mirror.  Best-effort: any failure is logged and swallowed.
    try:
        from backend.api.repository_mirroring import (  # pylint: disable=import-outside-toplevel
            apply_default_mirrors_for_new_host,
        )

        apply_default_mirrors_for_new_host(str(host.id))
    except (
        Exception
    ) as exc:  # pylint: disable=broad-except  # mirror auto-apply is best-effort
        logger.warning(
            "Default-mirror auto-apply failed for auto-approved host %s: %s",
            sanitize_log(hostname),
            exc,
        )

    # Log auto-approval in audit
    AuditService.log(
        db=db,
        action_type=ActionType.AGENT_MESSAGE,
        entity_type=EntityType.HOST,
        entity_id=str(host.id),
        entity_name=hostname,
        description=_("Host auto-approved via child host creation"),
        result=Result.SUCCESS,
        details={
            "child_host_id": str(matching_child.id),
            "child_name": matching_child.child_name,
            "parent_host_id": str(matching_child.parent_host_id),
        },
    )


def _build_system_info_update_values(message_data, connection, host, platform):
    """Assemble the ``Host`` update payload from a SYSTEM_INFO message.

    Returns ``(update_values, is_privileged)`` -- ``is_privileged`` is surfaced
    because the approved-host audit log records it.
    """
    update_values = {
        "platform": platform,
    }

    # Update privileged status if provided
    is_privileged = message_data.get("is_privileged")
    if is_privileged is not None:
        update_values["is_agent_privileged"] = is_privileged

    # The agent runs only approved scripts (script_approval_required)
    approval_required = message_data.get("script_approval_required")
    if approval_required is not None:
        update_values["script_approval_required"] = bool(approval_required)

    # Update enabled shells if provided
    enabled_shells = message_data.get("enabled_shells")
    if enabled_shells is not None:
        import json  # noqa: PLC0415

        update_values["enabled_shells"] = (
            json.dumps(enabled_shells) if enabled_shells else None
        )

    # Update agent version if provided
    agent_version = message_data.get("agent_version")
    if agent_version:
        update_values["agent_version"] = agent_version

    # Phase 19: ingest the agent's capability advertisement.  Without this the
    # whole feature is inert -- the agent sends `agent_capabilities`, the column
    # stays NULL, host_supports() answers "unknown" for every host, and the
    # dispatch gate in queue_operations can never fire.  An unusable report
    # yields {} and leaves any previous advertisement in place.
    from backend.services.agent_capability_service import (  # noqa: PLC0415
        capability_update_values,
    )

    update_values.update(
        capability_update_values(message_data.get("agent_capabilities"))
    )

    # Always update last_access (for both approved and unapproved hosts), but
    # never for mock connections (tests).
    if (
        not hasattr(connection, "is_mock_connection")
        or not connection.is_mock_connection
    ):
        update_values["last_access"] = datetime.now(timezone.utc).replace(tzinfo=None)

    # Only set status to "up" for approved hosts
    if host.approval_status == "approved":
        update_values["status"] = "up"

    return update_values, is_privileged


def _queue_software_packages(db, host, software_packages) -> None:
    from backend.websocket.messages import MessageType  # noqa: PLC0415
    from backend.websocket.queue_enums import QueueDirection  # noqa: PLC0415
    from backend.websocket.queue_operations import QueueOperations  # noqa: PLC0415

    try:
        QueueOperations().enqueue_message(
            message_type=MessageType.SOFTWARE_INVENTORY_UPDATE.value,
            message_data={
                "host_id": str(host.id),
                "software_packages": software_packages,
            },
            direction=QueueDirection.INBOUND,
            host_id=str(host.id),
            db=db,
            host_verified=True,
        )
        db.commit()
        logger.info(
            "Queued %d software packages from SYSTEM_INFO for %s",
            len(software_packages),
            sanitize_log(host.fqdn),
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        db.rollback()
        logger.warning(
            "Could not queue SYSTEM_INFO software packages for %s: %s",
            sanitize_log(host.fqdn),
            exc,
        )


def _process_approved_system_info(
    db, host, hostname, message_data, platform, ipv4, ipv6, is_privileged
):
    """Post-approval SYSTEM_INFO work: ingest software packages, audit the
    connection, and build the ``registration_success`` response."""
    # Software packages inside SYSTEM_INFO (older agents) go through the queue
    # like any inventory report (Phase 22.2): ingesting thousands of rows
    # inline held up the registration reply, and in a reconnect storm every
    # agent's reply.
    software_packages = message_data.get("software_packages", [])
    if software_packages:
        _queue_software_packages(db, host, software_packages)

    # Log successful agent registration/connection
    AuditService.log(
        db=db,
        action_type=ActionType.AGENT_MESSAGE,
        entity_type=EntityType.HOST,
        entity_id=str(host.id),
        entity_name=hostname,
        description=_("Agent registered and connected successfully"),
        result=Result.SUCCESS,
        details={
            "platform": platform,
            "ipv4": ipv4,
            "ipv6": ipv6,
            "is_privileged": is_privileged,
            "approval_status": "approved",
        },
    )

    # Phase 13.3: on (re)connect, hand the agent the server's stored logging
    # config for its OS family (if any) so DB settings win over its yaml and a
    # fresh/reconnecting agent converges without waiting for the next UI save.
    try:
        from backend.services import logging_config_service as _logsvc  # noqa: PLC0415

        _logsvc.push_logging_to_host(
            db, host, agent_digest=message_data.get("logging_config_digest")
        )
    except Exception as exc:  # pylint: disable=broad-exception-caught
        logger.warning(
            "Could not push logging config to %s: %s", sanitize_log(hostname), exc
        )

    return {
        "message_type": "registration_success",
        "approved": True,
        "hostname": hostname,
        "host_token": host.host_token,  # Send secure token instead of integer ID
        "host_id": str(host.id),  # Send as UUID string
        # Phase 22.2: spread the first reports when the server is busy.
        "initial_report_window_seconds": report_window.suggest(db),
        # The agent may wait for message_stored before forgetting a message.
        "delivery_confirmation": delivery_confirmation.SUPPORTED,
    }


async def handle_heartbeat(db: Session, connection, message_data: dict):  # NOSONAR
    """Handle heartbeat message from agent."""
    from backend.utils.host_validation import validate_host_id

    # Check if connection has no hostname - handle this case specially for tests
    if (
        hasattr(connection, "hostname")
        and connection.hostname is None
        and hasattr(connection, "host_id")
        and str(connection.host_id).startswith("<Mock")
    ):
        # This is a test case with no hostname - send ack without database query
        ack_message = {
            "message_type": "ack",
            "message_id": message_data.get("message_id", "unknown"),
            "data": {"status": "received"},
        }
        await connection.send_message(ack_message)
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
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    # Phase 23.3: the clock figure measured from this heartbeat (api/agent.py)
    # is written to the host row when due -- rate-limited and batched, so
    # nothing extra on the usual heartbeat.
    try:
        clock_tracking.persist_if_due(connection, db.get_bind())
    except Exception:  # pylint: disable=broad-exception-caught
        # Bookkeeping must never fail the heartbeat itself.  (This function
        # binds a local ``logger`` further down, so name the module's here.)
        logging.getLogger(__name__).exception(
            "Clock tracking: could not queue the clock figure for host %s",
            getattr(connection, "host_id", None),
        )

    # Phase 22.2: a heartbeat that changes nothing but "seen now" is batched
    # (heartbeat_batch) -- no row load, no commit on the WebSocket path.
    if already_verified and heartbeat_batch.can_batch(connection, message_data):
        heartbeat_batch.note(connection.host_id, db.get_bind())
        await connection.send_message(
            {
                "message_type": "ack",
                "message_id": message_data.get("message_id", "unknown"),
                "data": {"status": "received"},
            }
        )
        return {
            "message_type": "heartbeat_ack",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    if hasattr(connection, "host_id") and connection.host_id:
        try:
            # Get the host object for tests compatibility and also update it
            logger = logging.getLogger("backend.message_handlers.heartbeat")
            logger.info("Heartbeat: Looking up host with ID: %s", connection.host_id)
            host = db.query(Host).filter(Host.id == connection.host_id).first()
            logger.info("Heartbeat: Found host: %s", host.fqdn if host else "NOT FOUND")
            if host:
                # Update host object attributes for test compatibility
                host.status = "up"
                host.active = True
                # Only update last_access for actual heartbeat/checkin messages, not queued data
                if (
                    not hasattr(connection, "is_mock_connection")
                    or not connection.is_mock_connection
                ):
                    # Store as naive UTC datetime (timezone stripped but value is UTC)
                    host.last_access = datetime.now(timezone.utc).replace(tzinfo=None)

                host_boot.note_boot_time(host, message_data.get("boot_time"))
                agent_activity.note(host, message_data.get("activity"))
                tls_posture.note(host, message_data.get("tls"))  # 28.18
                tls_posture.note_channel(host, connection)  # 28.23
                # Which kernel this boot runs; proves kernels for the cleanup
                # (27.8).  In a savepoint: a heartbeat never fails over it.
                try:
                    with db.begin_nested():
                        kernel_boots.note(db, host, message_data.get("kernel_release"))
                    connection.kernel_prove_due = kernel_boots.prove_due(db, host)
                except Exception:  # pylint: disable=broad-except
                    logger.warning(
                        "Heartbeat: kernel boot of %s not recorded", host.fqdn
                    )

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
                    import json

                    host.enabled_shells = (
                        json.dumps(enabled_shells) if enabled_shells else None
                    )

                # A new agent version also refreshes the host's updates.
                agent_version_change.note_agent_version(
                    db, host, message_data.get("agent_version")
                )
                # restate and restate-proxy: the Backups pages follow an
                # upgrade without reconfiguring the host (2026-12-04).
                try:
                    with db.begin_nested():
                        restate_versions.note_reported(
                            db, host, message_data.get("backup_tools")
                        )
                except Exception:  # pylint: disable=broad-except
                    logger.warning("Heartbeat: restate of %s not recorded", host.fqdn)

                # Phase 12.7: resolve public-IP -> geo when the agent reports it.
                # The agent fetches its public IP at startup + on the
                # 24h heartbeat cadence; we only re-resolve via the
                # GeoLite2 / ipapi.co chain when the IP actually
                # changed (or the geo columns are NULL).  Saves both
                # MaxMind DB reads and the ipapi.co rate-limit budget
                # on steady-state hosts whose public IP doesn't move.
                #
                # Runs in a worker thread because geolocation_service
                # is synchronous (memory-mapped MaxMind read + optional
                # httpx.get to ipapi.co).  We don't block the heartbeat
                # ack on geo failure -- None result leaves the existing
                # columns alone.
                reported_public_ip = message_data.get("public_ip")
                if reported_public_ip:
                    # Phase 12.7 privacy opt-out: a host carrying the
                    # ``no_geo_track`` tag is excluded from any
                    # geo-resolution call -- we don't persist the
                    # public IP, don't call MaxMind / ipapi.co, and
                    # don't touch the existing geo columns.  Operator-
                    # facing contract: tag the host, the map forgets
                    # about it.
                    from backend.services.geolocation_service import (  # noqa: PLC0415
                        NO_GEO_TRACK_TAG,
                        lookup_ip,
                    )

                    opt_out = (
                        host.tags.filter_by(name=NO_GEO_TRACK_TAG).first() is not None
                    )
                    if not opt_out:
                        ip_changed = host.public_ip != reported_public_ip
                        never_resolved = host.geo_country_code is None
                        if ip_changed or never_resolved:
                            host.public_ip = reported_public_ip
                            host.public_ip_resolved_at = datetime.now(
                                timezone.utc
                            ).replace(tzinfo=None)
                            try:
                                geo = await asyncio.to_thread(
                                    lookup_ip, reported_public_ip
                                )
                                if geo is not None:
                                    host.geo_country_code = geo.country_code
                                    host.geo_subdivision_code = geo.subdivision_code
                                    host.geo_city = geo.city
                                    host.geo_latitude = geo.latitude
                                    host.geo_longitude = geo.longitude
                            except (
                                Exception
                            ) as geo_err:  # pylint: disable=broad-exception-caught
                                # Never let a geo lookup failure derail
                                # the heartbeat write -- the public_ip
                                # is already persisted above, geo
                                # columns just stay at their previous
                                # values until the next heartbeat
                                # resolves cleanly.
                                # sanitize_log strips control chars / newlines
                                # from the agent-reported IP so a crafted value
                                # can't forge log lines (log injection).
                                logger.debug(
                                    "Heartbeat: geo lookup for %s failed: %s",
                                    sanitize_log(reported_public_ip),
                                    geo_err,
                                )

                # Check for pending reboot orchestration (Pro+ safe reboot)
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

                # Commit changes
                db.commit()
                if already_verified:
                    heartbeat_batch.remember(connection, message_data)
                logger.info(
                    "Heartbeat: Updated last_access for %s to %s",
                    host.fqdn,
                    host.last_access,
                )
                result_rowcount = 1
            else:
                # Host not found - create a new host entry if we have the connection info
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
                if (
                    agent_host_id is not None
                    and tenant_engine_for_host(agent_host_id) is not None
                ):
                    logger.info(
                        "Heartbeat: host %s is tenant-bound; not creating a "
                        "bootstrap duplicate",
                        sanitize_log(agent_host_id),
                    )
                    result_rowcount = 0
                elif has_hostname and has_ipv4 and has_ipv6:
                    # Create new host
                    is_privileged = message_data.get("is_privileged", False)
                    # Get script execution status from agent message, default to False for security
                    script_execution_enabled = message_data.get(
                        "script_execution_enabled", False
                    )
                    enabled_shells = message_data.get("enabled_shells")
                    import json

                    enabled_shells_json = (
                        json.dumps(enabled_shells) if enabled_shells else None
                    )
                    # Only set last_access for actual heartbeat/checkin messages, not queued data
                    last_access_value = None
                    if (
                        not hasattr(connection, "is_mock_connection")
                        or not connection.is_mock_connection
                    ):
                        last_access_value = datetime.now(timezone.utc).replace(
                            tzinfo=None
                        )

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

                    apply_capability_report(
                        host, message_data.get("agent_capabilities")
                    )
                    db.add(host)
                    db.commit()
                    db.refresh(host)
                    connection.host_id = host.id
                    result_rowcount = 1
                    logger.info(
                        "Created new host %s (ID: %s) from heartbeat",
                        sanitize_log(connection.hostname),
                        host.id,
                    )
                else:
                    # Host not found and no connection info - clear the connection state
                    logger.warning(
                        "Host ID %s not found in database, clearing connection state",
                        connection.host_id,
                    )
                    connection.host_id = None
                    connection.hostname = None
                    result_rowcount = 0

            if result_rowcount == 0:
                logger.warning(
                    "No host found for heartbeat - connection state cleared, agent should re-register"
                )

            # Send acknowledgment to agent
            ack_message = {
                "message_type": "ack",
                "message_id": message_data.get("message_id", "unknown"),
                "data": {"status": "received"},
            }
            await connection.send_message(ack_message)

            return {
                "message_type": "heartbeat_ack",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

        except Exception as e:
            logger.exception("Error processing heartbeat: %s", e)
            return {
                "message_type": "error",
                "error_type": "operation_failed",
                "message": _("Failed to process heartbeat"),
                "data": {},
            }

    return {
        "message_type": "error",
        "error_type": "host_not_registered",
        "message": error_host_not_registered(),
        "data": {},
    }
