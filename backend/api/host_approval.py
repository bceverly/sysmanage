# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module houses host approval/rejection and OS update request API routes.
"""

import logging
from datetime import datetime, timezone

from cryptography import x509
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import sessionmaker

from backend.api.error_constants import error_host_not_found
from backend.api.host_utils import validate_host_approval_status
from backend.api.role_required import role_required
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence import db, models
from backend.persistence.models import HostChild
from backend.persistence.partitions import get_request_engine
from backend.persistence.tenant_context import get_active_tenant
from backend.security import agent_reenroll, host_credential
from backend.security.certificate_manager import certificate_manager
from backend.security.roles import SecurityRoles
from backend.services import child_link_proof, fleet_rate_hold, os_family
from backend.services.audit_service import ActionType, AuditService, EntityType
from backend.websocket import inbound_identity
from backend.websocket.messages import (
    create_command_message,
    create_host_approved_message,
)
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

router = APIRouter()
logger = logging.getLogger(__name__)
queue_ops = QueueOperations()


def _enabled_pms_for(session, identity):
    """The enabled package managers whose OS name means this host's OS,
    matched by the shared resolver ("Debian" -> "Debian GNU/Linux", 28.16)."""
    return [
        pm
        for pm in session.query(models.EnabledPackageManager).all()
        if os_family.matches_name(identity, pm.os_name)
    ]


def _apply_default_mirrors(host) -> None:
    """Auto-apply default mirror assignments; failures are logged only."""
    try:
        from backend.api.repository_mirroring import (
            apply_default_mirrors_for_new_host,
        )

        apply_default_mirrors_for_new_host(str(host.id))
    except (
        Exception
    ) as exc:  # pylint: disable=broad-except  # mirror auto-apply is best-effort
        logger.warning(
            "Default-mirror auto-apply failed for approved host %s: %s",
            host.fqdn,
            exc,
        )


def _child_by_hostname(session, hostname):
    """First unlinked HostChild whose hostname equals hostname."""
    return (
        session.query(HostChild)
        .filter(
            HostChild.hostname == hostname,
            HostChild.child_host_id.is_(None),
            HostChild.status.in_(["running", "creating"]),
        )
        .first()
    )


def _child_by_fqdn_prefix(session, host):
    """Unlinked HostChild whose hostname is a prefix of host.fqdn."""
    # Get all unlinked child hosts (running or creating) and check prefix match
    unlinked_children = (
        session.query(HostChild)
        .filter(
            HostChild.child_host_id.is_(None),
            HostChild.status.in_(["running", "creating"]),
            HostChild.hostname.isnot(None),
        )
        .all()
    )
    for child in unlinked_children:
        if host.fqdn.startswith(child.hostname + "."):
            return child
    return None


def _child_by_child_name(session, host_short_name):
    """Fallback match on child_name when the HostChild hostname is NULL.

    This handles cases where VMs were reported by agent before
    metadata was available (e.g., bhyve VMs discovered by listing).
    """
    matching_child = (
        session.query(HostChild)
        .filter(
            HostChild.child_name == host_short_name,
            HostChild.child_host_id.is_(None),
            HostChild.status.in_(["running", "creating"]),
            HostChild.hostname.is_(None),  # Only match if hostname is NULL
        )
        .first()
    )
    if matching_child:
        logger.info("Matched by child_name '%s'", host_short_name)
    return matching_child


def _find_matching_child(session, host):
    """Find the HostChild record this newly-approved host corresponds to.

    The hostname in HostChild might be short (e.g., "afedora") or FQDN
    while host.fqdn is always FQDN (e.g., "afedora.theeverlys.com"),
    so we also check if FQDN starts with the stored hostname.
    """
    host_short_name = host.fqdn.split(".")[0] if host.fqdn else None
    if not host_short_name:
        return None
    # First try exact FQDN match, then the short hostname, then a prefix
    # match, then the child_name fallback.
    return (
        _child_by_hostname(session, host.fqdn)
        or _child_by_hostname(session, host_short_name)
        or _child_by_fqdn_prefix(session, host)
        or _child_by_child_name(session, host_short_name)
    )


def _link_refusal(session, host, child):
    """Why ``host`` may not be linked as ``child`` (28.5), or None.

    The child row's name is the parent's report, so a parent could name any
    host waiting for approval: it is linked only when it is free (not the
    parent itself, nobody else's child) and no other parent names it too."""
    if inbound_identity.same_host(child.parent_host_id, host.id):
        return "a parent cannot be linked as its own child"
    if host.parent_host_id is not None and not inbound_identity.same_host(
        host.parent_host_id, child.parent_host_id
    ):
        return "the host is already another host's child"
    named = HostChild.hostname == child.hostname
    if child.hostname is None:
        named = (HostChild.hostname.is_(None)) & (
            HostChild.child_name == child.child_name
        )
    rival = (
        session.query(HostChild.id)
        .filter(
            named,
            HostChild.child_host_id.is_(None),
            HostChild.status.in_(["running", "creating"]),
            HostChild.parent_host_id != child.parent_host_id,
        )
        .first()
    )
    if rival is not None:
        return "more than one parent names this host"
    return None


def _link_child_host(session, host) -> None:
    """Link the approved host to a matching HostChild record, if any."""
    try:
        # Look for HostChild records that match this host's hostname
        # and haven't been linked yet (child_host_id is null)
        matching_child = _find_matching_child(session, host)
        if not matching_child:
            return
        why = _link_refusal(session, host, matching_child)
        if why is not None:
            inbound_identity.refuse(
                why + "; not linked",
                "host_approval",
                matching_child.parent_host_id,
                f"child={matching_child.id} host={host.id}",
            )
            return
        if not child_link_proof.mac_proves(
            session, host.id, child_link_proof.stored_macs(matching_child)
        ):
            # 28.5 (Bryan, 2026-12-20): a name is no proof.  The host is left
            # alone; the parent's next child list links it once a MAC it
            # reports for the VM is one of this host's own interfaces.
            logger.warning(
                "Not linking approved host %s (%s) to child %s of parent %s: "
                "matched by name only, no reported MAC address of the VM is "
                "one of the host's own interfaces (unresolvable edge case)",
                host.id,
                host.fqdn,
                matching_child.id,
                matching_child.parent_host_id,
            )
            return
        if matching_child.hostname is None:
            # Matched by child_name: the child takes the host's name.
            matching_child.hostname = host.fqdn
        # Link the child host to the approved host
        matching_child.child_host_id = host.id
        matching_child.link_proof = child_link_proof.PROOF_MAC
        matching_child.installed_at = datetime.now(timezone.utc).replace(tzinfo=None)
        # Update status from "creating" to "running" if needed
        if matching_child.status == "creating":
            matching_child.status = "running"
        # Also set parent_host_id on the host record for easier filtering
        host.parent_host_id = matching_child.parent_host_id
        session.commit()
        logger.info(
            "Linked child host %s to approved host %s (%s), parent=%s",
            matching_child.id,
            host.id,
            host.fqdn,
            matching_child.parent_host_id,
        )
    except Exception as e:
        # Don't fail the approval process if we can't link child host
        logger.exception(
            "Error linking child host for %s (%s): %s",
            host.id,
            host.fqdn,
            e,
        )


def _apply_default_repositories(session, host) -> None:
    """Apply default repositories for the host's OS; failures are logged."""
    try:
        from backend.api.default_repositories import (
            apply_default_repositories_to_host,
        )

        apply_default_repositories_to_host(session, host)
    except Exception as e:  # pylint: disable=broad-exception-caught
        # Don't fail the approval process if we can't apply default repos
        logger.warning(
            "Could not apply default repositories to host %s (%s): %s",
            host.id,
            host.fqdn,
            e,
        )


def _queue_enabled_package_managers(session, host) -> None:
    """Queue enable_package_manager commands for the host's OS."""
    try:
        # The host's OS, named by the shared resolver ("Debian GNU/Linux"
        # matches the settings name "Debian", 28.16 G10).
        identity = os_family.os_family(host)
        distribution = identity.name

        if not (distribution and host.is_agent_privileged):
            return
        # Get all enabled package managers for this OS
        enabled_pms = _enabled_pms_for(session, identity)
        if not enabled_pms:
            return
        for pm in enabled_pms:
            command_message = create_command_message(
                command_type="enable_package_manager",
                parameters={
                    "package_manager": pm.package_manager,
                    "os_name": pm.os_name,
                },
            )
            queue_ops.enqueue_message(
                message_type="command",
                message_data=command_message,
                direction=QueueDirection.OUTBOUND,
                host_id=str(host.id),
                db=session,
            )
        session.commit()
        logger.info(
            "Queued %d enabled package manager commands for newly approved host %s (%s)",
            len(enabled_pms),
            host.fqdn,
            distribution,
        )
    except Exception as e:
        # Don't fail the approval process if we can't apply enabled PMs
        logger.exception(
            "Error applying enabled package managers to %s (%s): %s",
            host.id,
            host.fqdn,
            e,
        )


def _queue_approval_notice(session, host) -> None:
    """Queue the host_approved message for the agent; failures are logged."""
    try:
        approval_message = create_host_approved_message(
            host_id=str(host.id),
            host_token=host_credential.deliverable(host),
            approval_status="approved",
            certificate=host.client_certificate,
        )

        # Enqueue the message to be sent to the agent
        queue_ops.enqueue_message(
            message_type="host_approved",
            message_data=approval_message,
            direction=QueueDirection.OUTBOUND,
            host_id=str(host.id),
            db=session,
        )
        # Commit the session to persist the queued message
        session.commit()
    except Exception as e:  # pylint: disable=broad-exception-caught
        # Don't fail the approval process if we can't enqueue the notification
        logger.warning(
            "Could not queue the approval notice for host %s (%s): %s",
            host.id,
            host.fqdn,
            e,
        )


def approve_pending(session, host, current_user) -> None:
    """Approve one pending host (committed here): its client certificate,
    default mirrors, child-host link, default repositories and package
    managers, the audit entry and the agent's notice.  The per-host route
    and the hosts grid's bulk approve (28.5) both come here."""
    host_id = str(host.id)
    # Generate client certificate for the approved host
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
    session.commit()

    # Phase 10.4.4 -- auto-apply default mirror assignments for the
    # newly-approved host.  Best-effort; any failure is logged and
    # swallowed so approval itself never breaks because of a
    # mirror engine quirk.
    _apply_default_mirrors(host)

    # Check if this host was created as a child host and link them
    _link_child_host(session, host)

    # Apply default repositories for this host's operating system
    _apply_default_repositories(session, host)

    # Apply enabled package managers for this host's operating system
    _queue_enabled_package_managers(session, host)

    # Audit log host approval
    # Says WHAT happened: as a generic "Updated host" an approval could not
    # be told from any other edit when reading the audit log (2026-11-05).
    AuditService.log(
        db=session,
        action_type=ActionType.UPDATE,
        entity_type=EntityType.HOST,
        description=_("Approved host '{name}'").format(name=host.fqdn),
        user_id=current_user.id,
        username=current_user.userid,
        entity_id=host_id,
        entity_name=host.fqdn,
        details={"approval_status": "approved"},
    )

    # Send host approval notification to the agent via WebSocket
    _queue_approval_notice(session, host)


@router.put("/host/{host_id}/approve", dependencies=[Depends(JWTBearer())])
def approve_host(
    host_id: str, current_user=Depends(require_authenticated_user)
):  # pylint: disable=duplicate-code
    """
    Approve a pending host registration
    """
    # Authorization is resolved on the MAIN engine by require_authenticated_user
    # (user/role data is server-global).  A host is bound to its tenant at
    # registration (via enrollment token) before approval, so the approval data
    # routes to the active tenant's engine; in collapsed/single-tenant mode this
    # is the same single application engine.
    if not current_user.has_role(SecurityRoles.APPROVE_HOST_REGISTRATION):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: APPROVE_HOST_REGISTRATION role required"),
        )

    # Capture the active tenant in the request's async context (the ContextVar
    # is resolved by get_request_engine via the middleware-bound value).
    tenant_id = get_active_tenant()
    bind = db.get_engine() if tenant_id is None else get_request_engine(tenant_id)
    session_local = sessionmaker(  # pylint: disable=duplicate-code
        autocommit=False, autoflush=False, bind=bind
    )

    with session_local() as session:
        # Find the host
        host = session.query(models.Host).filter(models.Host.id == host_id).first()

        if not host:
            raise HTTPException(status_code=404, detail=error_host_not_found())

        if host.approval_status != "pending":
            raise HTTPException(
                status_code=400, detail=_("Host is not in pending status")
            )

        # Approving commits first and then sends the host its default
        # repositories, package managers and mirrors: the four-eyes rate
        # hold is checked before anything is committed, so a held approval
        # has written nothing (Bryan's decision 24, 2026-12-18).
        fleet_rate_hold.hold_before_commit(session, [host.id])
        approve_pending(session, host, current_user)

        ret_host = models.Host(
            id=host.id,
            active=host.active,
            fqdn=host.fqdn,
            ipv4=host.ipv4,
            ipv6=host.ipv6,
            status=host.status,
            approval_status=host.approval_status,
            last_access=host.last_access,
        )

        return ret_host


@router.put(
    "/host/{host_id}/reject",
    dependencies=[
        Depends(JWTBearer()),
        role_required(SecurityRoles.APPROVE_HOST_REGISTRATION),
    ],
)
def reject_host(
    host_id: str, current_user=Depends(require_authenticated_user)
):  # pylint: disable=duplicate-code
    """
    Reject a pending host registration
    """
    # Authorization is resolved on the MAIN engine by require_authenticated_user
    # (user/role data is server-global).  The host's approval data is tenant-
    # scoped (bound at registration), so it routes to the active tenant's engine;
    # collapsed/single-tenant mode keeps using the single application engine.
    tenant_id = get_active_tenant()
    bind = db.get_engine() if tenant_id is None else get_request_engine(tenant_id)
    session_local = sessionmaker(  # pylint: disable=duplicate-code
        autocommit=False, autoflush=False, bind=bind
    )

    with session_local() as session:
        # Find the host
        host = session.query(models.Host).filter(models.Host.id == host_id).first()

        if not host:
            raise HTTPException(status_code=404, detail=error_host_not_found())

        if host.approval_status != "pending":
            raise HTTPException(
                status_code=400, detail=_("Host is not in pending status")
            )

        # Update approval status
        host.approval_status = "rejected"
        host.last_access = datetime.now(timezone.utc).replace(tzinfo=None)
        session.commit()

        # Audit log host rejection
        AuditService.log(
            db=session,
            action_type=ActionType.UPDATE,
            entity_type=EntityType.HOST,
            description=_("Rejected host '{name}'").format(name=host.fqdn),
            user_id=current_user.id,
            username=current_user.userid,
            entity_id=host_id,
            entity_name=host.fqdn,
            details={"approval_status": "rejected"},
        )

        ret_host = models.Host(
            id=host.id,
            active=host.active,
            fqdn=host.fqdn,
            ipv4=host.ipv4,
            ipv6=host.ipv6,
            status=host.status,
            approval_status=host.approval_status,
            last_access=host.last_access,
        )

        return ret_host


@router.post("/host/{host_id}/reenroll", dependencies=[Depends(JWTBearer())])
def reenroll_host(host_id: str, current_user=Depends(require_authenticated_user)):
    """Re-enroll a host whose agent lost its credential (Phase 22.0, 28.4).

    A reinstalled agent has no token, and a host that has one refuses every
    session that cannot present it.  This issues a one-time code
    (agent_reenroll, valid 24 hours, shown once): the agent that registers
    under the host's name with that code (``security.reenroll_code`` in its
    configuration) gets a new token and the old one stops working.

    Bryan's decision (2026-12-18): the code is required.  This used to clear
    the credential and hand the host's id to whichever agent registered its
    name first; now a registration without the code gets nothing of this
    host (no id, no token) and nothing about it changes.
    """
    if not current_user.has_role(SecurityRoles.APPROVE_HOST_REGISTRATION):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: APPROVE_HOST_REGISTRATION role required"),
        )
    tenant_id = get_active_tenant()
    bind = db.get_engine() if tenant_id is None else get_request_engine(tenant_id)
    session_local = sessionmaker(  # pylint: disable=duplicate-code
        autocommit=False, autoflush=False, bind=bind
    )
    with session_local() as session:
        host = session.query(models.Host).filter(models.Host.id == host_id).first()
        if not host:
            raise HTTPException(status_code=404, detail=error_host_not_found())
        code, expires = agent_reenroll.issue(host, current_user.userid)
        session.commit()
        AuditService.log(
            db=session,
            action_type=ActionType.UPDATE,
            entity_type=EntityType.HOST,
            description=_("Re-enrollment requested for host '{name}'").format(
                name=host.fqdn
            ),
            user_id=current_user.id,
            username=current_user.userid,
            entity_id=host_id,
            entity_name=host.fqdn,
            details={"reenroll_code_expires_at": expires.isoformat()},
        )
        return {
            "result": True,
            "approval_status": host.approval_status,
            "reenroll_code": code,
            "expires_at": expires.replace(tzinfo=timezone.utc).isoformat(),
        }


@router.post("/host/{host_id}/request-os-update", dependencies=[Depends(JWTBearer())])
def request_os_version_update(host_id: str):
    """
    Request an agent to update its OS version information.
    This sends a message via WebSocket to the agent requesting fresh OS data.
    """
    # Operator-facing: the host + queue data is tenant-scoped, so route to the
    # active tenant's engine (collapsed/single-tenant mode keeps the single
    # application engine).
    tenant_id = get_active_tenant()
    bind = db.get_engine() if tenant_id is None else get_request_engine(tenant_id)
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=bind)

    with session_local() as session:
        # Find the host
        host = session.query(models.Host).filter(models.Host.id == host_id).first()

        if not host:
            raise HTTPException(status_code=404, detail=error_host_not_found())

        validate_host_approval_status(host)

        # Create command message for OS version update request
        command_message = create_command_message(
            command_type="update_os_version", parameters={}
        )

        # Enqueue command to agent via message queue
        queue_ops.enqueue_message(
            message_type="command",
            message_data=command_message,
            direction=QueueDirection.OUTBOUND,
            host_id=host_id,
            db=session,
        )
        # Commit the session to persist the queued message
        session.commit()

        return {"result": True, "message": _("OS version update requested")}


@router.post(
    "/host/{host_id}/request-updates-check", dependencies=[Depends(JWTBearer())]
)
def request_updates_check(host_id: str):
    """
    Request an agent to check for available updates.
    This sends a message via WebSocket to the agent requesting an update check.
    """
    # Operator-facing: the host + queue data is tenant-scoped, so route to the
    # active tenant's engine (collapsed/single-tenant mode keeps the single
    # application engine).
    tenant_id = get_active_tenant()
    bind = db.get_engine() if tenant_id is None else get_request_engine(tenant_id)
    session_local = sessionmaker(  # pylint: disable=duplicate-code
        autocommit=False, autoflush=False, bind=bind
    )

    with session_local() as session:
        # Find the host
        host = session.query(models.Host).filter(models.Host.id == host_id).first()

        if not host:
            raise HTTPException(status_code=404, detail=error_host_not_found())

        validate_host_approval_status(host)

        # Create command message for updates check request
        command_message = create_command_message(
            command_type="check_updates", parameters={}
        )

        # Enqueue command to agent via message queue
        queue_ops.enqueue_message(
            message_type="command",
            message_data=command_message,
            direction=QueueDirection.OUTBOUND,
            host_id=host_id,
            db=session,
        )
        # Commit the session to persist the queued message
        session.commit()

        return {"result": True, "message": _("Updates check requested")}
