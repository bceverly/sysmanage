# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Fleet management REST API endpoints for sending commands to agents
and managing the fleet of connected systems.
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.api.error_constants import error_host_not_found
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import fleet_four_eyes, reboot_safety
from backend.services.dispatch_audit import audit_sent
from backend.websocket.connection_manager import connection_manager
from backend.websocket.messages import CommandMessage, CommandType, MessageType
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

logger = logging.getLogger(__name__)
router = APIRouter()
queue_ops = QueueOperations()


# Pydantic models for API requests
class CommandRequest(BaseModel):
    """Request model for fleet commands."""

    command_type: CommandType
    parameters: dict = {}
    timeout: int = 300


class ShellCommandRequest(BaseModel):
    """Request model for shell commands."""

    command: str
    timeout: int = 300
    working_directory: Optional[str] = None


class PackageRequest(BaseModel):
    """Request model for package operations."""

    package_name: str
    version: Optional[str] = None
    timeout: int = 300


class ServiceRequest(BaseModel):
    """Request model for service operations."""

    service_name: str
    timeout: int = 300


class BroadcastRequest(BaseModel):
    """Request model for broadcast messages."""

    message: str
    message_type: MessageType = MessageType.COMMAND


# Fleet status and information endpoints


def _require_role(current_user, role: SecurityRoles, denied: str) -> None:
    """Refuse a caller without ``role``.  These routes queue commands that
    act on hosts -- a generic command can be ``execute_shell`` -- so a login
    alone is not enough (ROADMAP 28.1 / 28.5: they checked no role)."""
    if not current_user.has_role(role):
        raise HTTPException(status_code=403, detail=denied)


def _run_script_denied() -> str:
    """The 403 detail for a caller without RUN_SCRIPT."""
    return _("Permission denied: RUN_SCRIPT role required")


def _audit_one(db: Session, current_user, host, description: str, details) -> None:
    """Audit a command queued for one host (28.2: these wrote no entry)."""
    audit_sent(
        db,
        current_user,
        description,
        entity_id=str(host.id),
        entity_name=host.fqdn,
        details=details,
    )


def _tenant_agents(db: Session) -> list:
    """Connected agents that are the active tenant's hosts."""
    mine = _tenant_hostnames(db)
    return [
        a for a in connection_manager.get_active_agents() if a.get("hostname") in mine
    ]


def _tenant_hostnames(db: Session) -> set:
    """The FQDNs of the active tenant's hosts.  The connection manager holds
    every agent this process serves, whichever tenant it belongs to."""
    return {row[0] for row in db.query(models.Host.fqdn).all()}


@router.get("/fleet/status")
def get_fleet_status(
    db: Session = Depends(get_tenant_db), _dependencies=Depends(JWTBearer())
):
    """Get status of the active tenant's connected agents."""
    agents = _tenant_agents(db)
    return {"total_agents": len(agents), "agents": agents}


@router.get("/fleet/agents")
def list_agents(
    db: Session = Depends(get_tenant_db), _dependencies=Depends(JWTBearer())
):
    """List the active tenant's connected agents with their details."""
    return _tenant_agents(db)


@router.get("/fleet/agent/{hostname}")
def get_agent(
    hostname: str,
    db: Session = Depends(get_tenant_db),
    _dependencies=Depends(JWTBearer()),
):
    """Get details of one of the active tenant's agents by hostname."""
    agent = connection_manager.get_agent_by_hostname(hostname)
    if agent and hostname not in _tenant_hostnames(db):
        agent = None  # another tenant's host: as if it were not connected
    if not agent:
        raise HTTPException(
            status_code=404, detail=_("Agent with hostname %s not found") % hostname
        )
    return agent


# Command sending endpoints


@router.post("/fleet/agent/{hostname}/command")
def send_command_to_agent(
    hostname: str,
    command: CommandRequest,
    db: Session = Depends(get_tenant_db),
    _dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Send a command to a specific agent by hostname."""
    _require_role(
        current_user,
        SecurityRoles.RUN_SCRIPT,
        _run_script_denied(),
    )
    # Look up host by hostname
    host = db.query(models.Host).filter(models.Host.fqdn == hostname).first()
    if not host:
        raise HTTPException(status_code=404, detail=error_host_not_found())

    # Create and send command
    cmd_message = CommandMessage(
        command.command_type, command.parameters, command.timeout
    )

    queue_ops.enqueue_message(
        message_type="command",
        message_data=cmd_message.to_dict(),
        direction=QueueDirection.OUTBOUND,
        host_id=str(host.id),
        db=db,
    )
    # Commit the session to persist the queued message
    db.commit()
    _audit_one(
        db,
        current_user,
        host,
        f"Sent command {command.command_type.value} to host {host.fqdn}",
        {
            "command_id": cmd_message.message_id,
            "command_type": command.command_type.value,
            "parameter_names": sorted(command.parameters),
        },
    )

    return {
        "status": "sent",
        "command_id": cmd_message.message_id,
        "message": _("Command {command_type} sent to {hostname}").format(
            command_type=command.command_type.value, hostname=hostname
        ),
    }


@router.post("/fleet/agent/{hostname}/shell")
def execute_shell_command(
    hostname: str,
    shell_request: ShellCommandRequest,
    db: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Execute a shell command on a specific agent."""
    _require_role(
        current_user,
        SecurityRoles.RUN_SCRIPT,
        _run_script_denied(),
    )
    # Look up host by hostname
    host = db.query(models.Host).filter(models.Host.fqdn == hostname).first()
    if not host:
        raise HTTPException(status_code=404, detail=error_host_not_found())

    parameters = {
        "command": shell_request.command,
        "working_directory": shell_request.working_directory,
    }

    cmd_message = CommandMessage(
        CommandType.EXECUTE_SHELL, parameters, shell_request.timeout
    )

    queue_ops.enqueue_message(
        message_type="command",
        message_data=cmd_message.to_dict(),
        direction=QueueDirection.OUTBOUND,
        host_id=str(host.id),
        db=db,
    )
    # Commit the session to persist the queued message
    db.commit()
    _audit_one(
        db,
        current_user,
        host,
        f"Sent a shell command to host {host.fqdn}",
        {
            "command_id": cmd_message.message_id,
            "command_type": CommandType.EXECUTE_SHELL.value,
            "command": shell_request.command[:200],
        },
    )

    return {
        "status": "sent",
        "command_id": cmd_message.message_id,
        "command": shell_request.command,
        "message": _("Shell command sent to {hostname}").format(hostname=hostname),
    }


@router.post("/fleet/agent/{hostname}/install-package")
def install_package(
    hostname: str,
    package_request: PackageRequest,
    db: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Install a package on a specific agent."""
    _require_role(
        current_user,
        SecurityRoles.ADD_PACKAGE,
        _("Permission denied: ADD_PACKAGE role required"),
    )
    # Look up host by hostname
    host = db.query(models.Host).filter(models.Host.fqdn == hostname).first()
    if not host:
        raise HTTPException(status_code=404, detail=error_host_not_found())

    parameters = {
        "package_name": package_request.package_name,
        "version": package_request.version,
    }

    cmd_message = CommandMessage(
        CommandType.INSTALL_PACKAGE, parameters, package_request.timeout
    )

    queue_ops.enqueue_message(
        message_type="command",
        message_data=cmd_message.to_dict(),
        direction=QueueDirection.OUTBOUND,
        host_id=str(host.id),
        db=db,
    )
    # Commit the session to persist the queued message
    db.commit()
    _audit_one(
        db,
        current_user,
        host,
        f"Sent package install of {package_request.package_name} "
        f"to host {host.fqdn}",
        {
            "command_id": cmd_message.message_id,
            "command_type": CommandType.INSTALL_PACKAGE.value,
            "package_name": package_request.package_name,
            "version": package_request.version,
        },
    )

    return {
        "status": "sent",
        "command_id": cmd_message.message_id,
        "package": package_request.package_name,
        "message": _("Package installation command sent to {hostname}").format(
            hostname=hostname
        ),
    }


@router.post("/fleet/agent/{hostname}/restart-service")
def restart_service(
    hostname: str,
    service_request: ServiceRequest,
    db: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Restart a service on a specific agent."""
    _require_role(
        current_user,
        SecurityRoles.RESTART_HOST_SERVICE,
        _("Permission denied: RESTART_HOST_SERVICE role required"),
    )
    # Look up host by hostname
    host = db.query(models.Host).filter(models.Host.fqdn == hostname).first()
    if not host:
        raise HTTPException(status_code=404, detail=error_host_not_found())

    parameters = {"service_name": service_request.service_name}

    cmd_message = CommandMessage(
        CommandType.RESTART_SERVICE, parameters, service_request.timeout
    )

    queue_ops.enqueue_message(
        message_type="command",
        message_data=cmd_message.to_dict(),
        direction=QueueDirection.OUTBOUND,
        host_id=str(host.id),
        db=db,
    )
    # Commit the session to persist the queued message
    db.commit()
    _audit_one(
        db,
        current_user,
        host,
        f"Sent restart of service {service_request.service_name} "
        f"to host {host.fqdn}",
        {
            "command_id": cmd_message.message_id,
            "command_type": CommandType.RESTART_SERVICE.value,
            "service_name": service_request.service_name,
        },
    )

    return {
        "status": "sent",
        "command_id": cmd_message.message_id,
        "service": service_request.service_name,
        "message": _("Service restart command sent to {hostname}").format(
            hostname=hostname
        ),
    }


@router.post("/fleet/agent/{hostname}/update-system")
def update_system(
    hostname: str,
    db: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Trigger system updates on a specific agent."""
    _require_role(
        current_user,
        SecurityRoles.APPLY_SOFTWARE_UPDATE,
        _("Permission denied: APPLY_SOFTWARE_UPDATE role required"),
    )
    # Look up host by hostname
    host = db.query(models.Host).filter(models.Host.fqdn == hostname).first()
    if not host:
        raise HTTPException(status_code=404, detail=error_host_not_found())

    cmd_message = CommandMessage(
        CommandType.UPDATE_SYSTEM, {}, 1800
    )  # 30 minute timeout

    queue_ops.enqueue_message(
        message_type="command",
        message_data=cmd_message.to_dict(),
        direction=QueueDirection.OUTBOUND,
        host_id=str(host.id),
        db=db,
    )
    # Commit the session to persist the queued message
    db.commit()
    _audit_one(
        db,
        current_user,
        host,
        f"Sent system update to host {host.fqdn}",
        {
            "command_id": cmd_message.message_id,
            "command_type": CommandType.UPDATE_SYSTEM.value,
        },
    )

    return {
        "status": "sent",
        "command_id": cmd_message.message_id,
        "message": _("System update command sent to {hostname}").format(
            hostname=hostname
        ),
    }


@router.post("/fleet/agent/{hostname}/reboot")
def reboot_system(
    hostname: str,
    db: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Reboot a specific agent system."""
    _require_role(
        current_user,
        SecurityRoles.REBOOT_HOST,
        _("Permission denied: REBOOT_HOST role required"),
    )
    # Look up host by hostname
    host = db.query(models.Host).filter(models.Host.fqdn == hostname).first()
    if not host:
        raise HTTPException(status_code=404, detail=error_host_not_found())
    reboot_safety.refuse_if_unsafe(host)  # it may not boot (2026-11-19)

    cmd_message = CommandMessage(
        CommandType.REBOOT_SYSTEM, {}, 60
    )  # Short timeout before reboot

    queue_ops.enqueue_message(
        message_type="command",
        message_data=cmd_message.to_dict(),
        direction=QueueDirection.OUTBOUND,
        host_id=str(host.id),
        db=db,
    )
    # Commit the session to persist the queued message
    db.commit()
    _audit_one(
        db,
        current_user,
        host,
        f"Sent reboot to host {host.fqdn}",
        {
            "command_id": cmd_message.message_id,
            "command_type": CommandType.REBOOT_SYSTEM.value,
        },
    )

    return {
        "status": "sent",
        "command_id": cmd_message.message_id,
        "message": _("Reboot command sent to {hostname}").format(hostname=hostname),
    }


# Broadcast endpoints


def _enqueue_command_for_hosts(db: Session, host_ids: list, message_dict: dict) -> int:
    """Enqueue one OUTBOUND row of ``message_dict`` per host_id.  Direct
    ``connection_manager.broadcast_to_*`` calls bypass the queue, lose
    messages on transient disconnects, and never reach offline agents --
    fan-out must always go through the queue."""
    enqueued = 0
    for host_id in host_ids:
        try:
            queue_ops.enqueue_message(
                message_type="command",
                message_data=message_dict,
                direction=QueueDirection.OUTBOUND,
                host_id=str(host_id),
                db=db,
            )
            enqueued += 1
        except Exception:  # pylint: disable=broad-exception-caught
            # Per-host failure must not abort the rest of the fan-out:
            # one failed enqueue (e.g. row-level constraint violation,
            # transient DB error) shouldn't drop messages for the other
            # hosts in the same broadcast.  Caller commits if any rows
            # succeeded.
            logger.exception(
                "Failed to enqueue broadcast command for host_id=%s; "
                "skipping this host",
                host_id,
            )
            continue
    if enqueued:
        db.commit()
    return enqueued


@router.post("/fleet/broadcast/command")
def broadcast_command(
    command: CommandRequest,
    db: Session = Depends(get_tenant_db),
    _dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Broadcast a command to every active host (queued; offline hosts
    receive it on reconnect).  Held for a second approver when four-eyes
    asks for it (28.5)."""
    _require_role(
        current_user,
        SecurityRoles.RUN_SCRIPT,
        _run_script_denied(),
    )
    return _hold_or_send_command(
        db, current_user, _command_request(command, _active_host_ids(db), None)
    )


@router.post("/fleet/broadcast/shell")
def broadcast_shell_command(
    shell_request: ShellCommandRequest,
    db: Session = Depends(get_tenant_db),
    _dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Broadcast a shell command to every active host (queued).  Held for
    a second approver when four-eyes asks for it (28.5)."""
    _require_role(
        current_user,
        SecurityRoles.RUN_SCRIPT,
        _run_script_denied(),
    )
    request = {
        "command": shell_request.command,
        "working_directory": shell_request.working_directory,
        "timeout": shell_request.timeout,
        "host_ids": _active_host_ids(db),
    }
    held = fleet_four_eyes.hold(
        db,
        current_user,
        kind=fleet_four_eyes.FLEET_SHELL,
        host_ids=request["host_ids"],
        request=request,
        name=shell_request.command[:200],
    )
    return held or _perform_shell(db, current_user, request)


@router.post("/fleet/platform/{platform}/command")
def send_command_to_platform(
    platform: str,
    command: CommandRequest,
    db: Session = Depends(get_tenant_db),
    _dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Queue a command for every active host on a specific platform
    (e.g., 'Linux', 'Darwin', 'Windows')."""
    _require_role(
        current_user,
        SecurityRoles.RUN_SCRIPT,
        _run_script_denied(),
    )
    host_ids = _active_host_ids(db, platform)
    if not host_ids:
        raise HTTPException(
            status_code=404, detail=_("No agents found for platform %s") % platform
        )
    return _hold_or_send_command(
        db, current_user, _command_request(command, host_ids, platform)
    )


# --- four-eyes for fleet-wide commands (28.5) --------------------------------
# A fan-out is resolved to its host list when it is asked for; a held one is
# stored as that list, and approving it sends exactly that command to exactly
# those hosts (any since deleted are skipped).


def _active_host_ids(db: Session, platform: Optional[str] = None) -> list:
    query = db.query(models.Host.id).filter(models.Host.active.is_(True))
    if platform is not None:
        query = query.filter(models.Host.platform == platform)
    return [str(row[0]) for row in query.all()]


def _still_here(db: Session, host_ids: list) -> list:
    """Those of ``host_ids`` that still exist (a host may be deleted while
    its command waits for approval)."""
    if not host_ids:
        return []
    have = {
        str(row[0])
        for row in db.query(models.Host.id).filter(models.Host.id.in_(host_ids)).all()
    }
    return [host_id for host_id in host_ids if host_id in have]


def _split_by_approval(db: Session, host_ids: list) -> tuple:
    """(approved, not yet approved) of ``host_ids``, order kept.  Both are
    queued: a host still waiting for approval gets the command once it is
    approved (the outbound processor holds it until then), so it is
    reported apart from the hosts it goes to now."""
    if not host_ids:
        return [], []
    approved = {
        str(row[0])
        for row in db.query(models.Host.id).filter(
            models.Host.id.in_(host_ids), models.Host.approval_status == "approved"
        )
    }
    return (
        [host_id for host_id in host_ids if host_id in approved],
        [host_id for host_id in host_ids if host_id not in approved],
    )


def _enqueue_split(db: Session, host_ids: list, message_dict: dict) -> tuple:
    """Queue ``message_dict`` for ``host_ids``: (sent now, waiting for the
    host's approval)."""
    approved, waiting = _split_by_approval(db, _still_here(db, host_ids))
    return (
        _enqueue_command_for_hosts(db, approved, message_dict),
        _enqueue_command_for_hosts(db, waiting, message_dict),
    )


def _with_waiting(answer: dict, waiting: int) -> dict:
    """Add the hosts that get the command once they are approved."""
    answer["awaiting_host_approval"] = waiting
    if waiting:
        extra = _(
            "Hosts that get the command once they are approved "
            "(not approved yet): {count}"
        ).format(count=waiting)
        answer["message"] = f"{answer['message']}. {extra}"
    return answer


def _command_request(command: CommandRequest, host_ids: list, platform) -> dict:
    return {
        "command_type": CommandType(command.command_type).value,
        "parameters": command.parameters,
        "timeout": command.timeout,
        "platform": platform,
        "host_ids": host_ids,
    }


def _hold_or_send_command(db: Session, current_user, request: dict) -> dict:
    # Four-eyes counts every host the command will reach, hosts not yet
    # approved included: they get it the moment they are approved, so
    # leaving them out would let a command reach more hosts than the
    # threshold without a second person (28.5).
    held = fleet_four_eyes.hold(
        db,
        current_user,
        kind=fleet_four_eyes.FLEET_COMMAND,
        host_ids=request["host_ids"],
        request=request,
        name=request["command_type"],
    )
    return held or _perform_command(db, current_user, request)


def _audit_many(db: Session, current_user, description: str, details) -> None:
    """Audit a command queued for many hosts: unheld, or performed once
    approved (28.2: an unheld fan-out wrote no entry)."""
    audit_sent(
        db,
        current_user,
        description,
        entity_name=f"{details.get('sent_to')} hosts",
        details=details,
    )


def _perform_command(db: Session, current_user, request: dict) -> dict:
    """Send the command ``request`` names to the hosts it names."""
    command_type = CommandType(request["command_type"])
    cmd_message = CommandMessage(
        command_type, request["parameters"], request["timeout"]
    )
    sent_count, waiting = _enqueue_split(db, request["host_ids"], cmd_message.to_dict())
    platform = request.get("platform")
    _audit_many(
        db,
        current_user,
        f"Sent command {command_type.value} to {sent_count} hosts",
        {
            "command_id": cmd_message.message_id,
            "command_type": command_type.value,
            "parameter_names": sorted(request["parameters"] or {}),
            "platform": platform,
            "sent_to": sent_count,
            "awaiting_host_approval": waiting,
        },
    )
    if platform is None:
        return _with_waiting(
            {
                "status": "broadcast",
                "command_id": cmd_message.message_id,
                "sent_to": sent_count,
                "message": _(
                    "Command {command_type} broadcast to {sent_count} agents"
                ).format(command_type=command_type.value, sent_count=sent_count),
            },
            waiting,
        )
    return _with_waiting(
        {
            "status": "sent",
            "command_id": cmd_message.message_id,
            "platform": platform,
            "sent_to": sent_count,
            "message": _(
                "Command {command_type} sent to {sent_count} {platform} agents"
            ).format(
                command_type=command_type.value,
                sent_count=sent_count,
                platform=platform,
            ),
        },
        waiting,
    )


def _perform_shell(db: Session, current_user, request: dict) -> dict:
    """Send the shell command ``request`` names to the hosts it names."""
    parameters = {
        "command": request["command"],
        "working_directory": request["working_directory"],
    }
    cmd_message = CommandMessage(
        CommandType.EXECUTE_SHELL, parameters, request["timeout"]
    )
    sent_count, waiting = _enqueue_split(db, request["host_ids"], cmd_message.to_dict())
    _audit_many(
        db,
        current_user,
        f"Sent a shell command to {sent_count} hosts",
        {
            "command_id": cmd_message.message_id,
            "command_type": CommandType.EXECUTE_SHELL.value,
            "command": request["command"][:200],
            "sent_to": sent_count,
            "awaiting_host_approval": waiting,
        },
    )
    return _with_waiting(
        {
            "status": "broadcast",
            "command_id": cmd_message.message_id,
            "command": request["command"],
            "sent_to": sent_count,
            "message": _("Shell command broadcast to {sent_count} agents").format(
                sent_count=sent_count
            ),
        },
        waiting,
    )


fleet_four_eyes.register(
    fleet_four_eyes.FLEET_COMMAND,
    role=SecurityRoles.RUN_SCRIPT,
    denied=_run_script_denied,
    perform=_perform_command,
)
fleet_four_eyes.register(
    fleet_four_eyes.FLEET_SHELL,
    role=SecurityRoles.RUN_SCRIPT,
    denied=_run_script_denied,
    perform=_perform_shell,
)
