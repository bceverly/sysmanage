# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Core message handlers for SysManage agent WebSocket communication.
Handles authentication, system info, and heartbeat messages from agents.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from backend.api.error_constants import error_host_not_registered
from backend.api.host_registration import tenant_host_refusal
from backend.api.message_handlers_heartbeat import handle_heartbeat
from backend.i18n import _
from backend.persistence.models import Host, HostChild
from backend.security import (
    agent_identity,
    agent_mtls,
    command_keys,
    host_credential,
    pending_cap,
    session_binding,
)
from backend.services import agent_version_change
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket import delivery_confirmation, inbound_identity, report_window

# Use standard logger that respects /etc/sysmanage.yaml configuration
logger = logging.getLogger(__name__)

# handle_heartbeat lives in message_handlers_heartbeat; callers import it here.
__all__ = [
    "validate_host_authentication",
    "handle_system_info",
    "handle_heartbeat",
]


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
        host = (
            db.query(Host)
            .filter(Host.host_token.in_(host_credential.lookup_forms(host_token)))
            .first()
        )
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
            details={"host_token_sha256": host_credential.fingerprint(host_token)},
            error_message="Host with token is not registered",
        )

        error_message = {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": _("Host with token is not registered. Please re-register."),
            "data": {"host_token_sha256": host_credential.fingerprint(host_token)},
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

    Phase 13.1 #2: a ``host_id`` bound to a tenant sends the host row and ALL
    its writes to that tenant's database, where ``/host/register`` made it;
    resolved from the agent's ``host_id``, not ``db``, or
    ``update_or_create_host`` (by FQDN) would add a DUPLICATE bootstrap host.

    Inert when multi-tenancy is off or the host is unbound: the passed ``db``
    is used.  Either way its connection is taken off the event loop (28.20)."""
    from backend.persistence import off_loop, partitions

    agent_host_id = message_data.get("host_id")
    tenant_engine = (
        partitions.tenant_engine_for_host(agent_host_id) if agent_host_id else None
    )
    if tenant_engine is None:
        await off_loop.take_connection(db)
        refusal = tenant_host_refusal(db, message_data)
        if refusal is not None:
            return refusal
        return await _handle_system_info_impl(db, connection, message_data)

    # Bound host → run the whole handler on its tenant's database so the host
    # upsert, approval, status, and software writes all land there.
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=tenant_engine)
    with session_local() as tenant_db:
        await off_loop.take_connection(tenant_db)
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


def _proven_host(claim, hostname):
    """The host the session proved it is, when it reports that host's own
    name; None otherwise (a new host, or a host renamed on its own)."""
    host = claim.host
    if host is not None and hostname and host.fqdn == hostname:
        return host
    return None


def _pending_cap_refusal(db, claim, hostname, auto_approve_token):
    """28.4 (Bryan, 2026-12-18): the reply refusing a SYSTEM_INFO that would
    create a new pending host while the database is at the pending-host cap
    (pending_cap), else None.  A known host, a child with an auto-approve
    token and a host already on record by name are never refused here."""
    if claim.host is not None or auto_approve_token or not hostname:
        return None
    if db.query(Host.id).filter(Host.fqdn == hostname).first() is not None:
        return None
    if not pending_cap.over_cap(db):
        return None
    return {
        "message_type": "error",
        "error_type": "too_many_pending_hosts",
        "message": _(
            "Too many hosts are waiting for approval. Try again later, or ask "
            "an administrator to approve or remove pending hosts."
        ),
        "data": {},
    }


def _identity_refusal(db, connection, claim, message_data):
    """28.5: the reply refusing a SYSTEM_INFO whose host name is not a plain
    name, or is ANOTHER host's name, else None.

    The session has proven host A (its id and token).  The host row it is
    bound to, sent commands for and handed the token of is looked up by the
    NAME it reports -- so a compromised A reporting B's name took over B:
    B's token and id came back, and B's commands went to A."""
    hostname = message_data.get("hostname")
    if hostname and inbound_identity.clean_hostname(hostname) is None:
        inbound_identity.refuse(
            "host name is not a plain name",
            "system_info",
            getattr(claim.host, "id", None),
            str(hostname)[:80],
        )
        return {
            "message_type": "error",
            "error_type": "invalid_hostname",
            "message": _("Invalid hostname format"),
            "data": {},
        }
    host = claim.host
    if host is None or not hostname or host.fqdn == hostname:
        return None
    other = db.query(Host).filter(Host.fqdn == hostname, Host.id != host.id).first()
    if other is None:
        return None
    inbound_identity.refuse(
        "reports the name of another host", "system_info", host.id, other.id
    )
    refused = agent_identity.Claim(
        agent_identity.REFUSED, other, agent_identity.CREDENTIAL_REQUIRED
    )
    return _refuse_claim(db, connection, refused, message_data)


def _certificate_refusal(db, connection, claim):
    """Agent mutual TLS (25.10): the reply refusing this session, or None.

    Checked once the session has proven its host, for approved hosts only --
    a host waiting for approval has no certificate to present.  The
    certificate is the one nginx forwarded on the WebSocket upgrade.

    No bootstrap here (28.4): under enforcement a host with no current
    certificate is refused like any other, and its agent asks for one at
    POST /api/agent/certificate (the one route that serves it on its token)
    and reconnects.  Letting the session through instead meant an agent too
    old to ask kept its full session under "enforced"."""
    host = claim.host
    if host is None or host.approval_status != "approved":
        return None
    decision = agent_mtls.check_host(
        host, getattr(connection, "client_cert_header", None)
    )
    if decision.noted:
        db.commit()
    if decision.allowed:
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
    refusal = _identity_refusal(
        db, connection, claim, message_data
    ) or _pending_cap_refusal(db, claim, hostname, auto_approve_token)
    if refusal is not None:
        return refusal
    # Stored, shown and passed on to other systems: plain addresses only.
    ipv4 = inbound_identity.clean_ip(message_data.get("ipv4"))
    ipv6 = inbound_identity.clean_ip(message_data.get("ipv6"))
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
            known_host=_proven_host(claim, hostname),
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
            HostChild.auto_approve_token.in_(
                host_credential.lookup_forms(auto_approve_token)
            ),
            HostChild.status.in_(["creating", "running", "pending"]),
        )
        .first()
    )

    if not matching_child:
        # A one-way label of the token, never any of its characters (28.5).
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.warning(
            "Auto-approve token provided but no matching child host found "
            "(sha256 %s)",
            host_credential.fingerprint(auto_approve_token),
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
    # The token SysManage handed out when it created the child is the proof
    # (28.5): a parent may release this host when it stops listing the VM.
    matching_child.link_proof = "token"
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

    reply = {
        "message_type": "registration_success",
        "approved": True,
        "hostname": hostname,
        # Only a token minted in this exchange (a host that had none); an
        # agent keeps the one it holds when this carries none (28.5).
        "host_token": host_credential.deliverable(host),
        "host_id": str(host.id),  # Send as UUID string
        # Phase 22.2: spread the first reports when the server is busy.
        "initial_report_window_seconds": report_window.suggest(db),
        # The agent may wait for message_stored before forgetting a message.
        "delivery_confirmation": delivery_confirmation.SUPPORTED,
        # The identity again, under "data": the part of a message the
        # signature covers.  An agent that holds command keys accepts a
        # CHANGED identity only from a signed registration_success whose
        # signed data names it (ROADMAP 28.2).
        "data": {
            "host_id": str(host.id),
            "host_token": host_credential.deliverable(host),
        },
    }
    return command_keys.sign_envelope(reply, host.id)
