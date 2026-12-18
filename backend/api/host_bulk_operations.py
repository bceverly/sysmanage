# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Reboot, shut down, update the agent on, or deploy OpenTelemetry to the
hosts checked in the hosts grid, in ONE request (ROADMAP 28.5, 2026-12-17).

The Hosts page used to call the per-host route once per checked host, so the
server never saw a fleet-wide request and four-eyes for fleet-wide power
(``services/fleet_four_eyes``) could not hold it.  Each route here takes the
host ids, checks the same role as the per-host route, keeps only the hosts of
the active tenant (any other id is skipped as "Host not found", as the
per-host route answers 404), and above the tenant's threshold waits for a
second approver holding that role.  The per-host routes stay as they are.
"""

import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from backend.api.error_constants import error_host_not_found
from backend.api.opentelemetry import deployment as otel
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence import db as db_module
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import fleet_four_eyes, reboot_safety
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.websocket.messages import create_command_message
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

router = APIRouter(dependencies=[Depends(JWTBearer())])
queue_ops = QueueOperations()

# Request kinds (at most 16 characters: the column's width).
HOST_REBOOT = "host_reboot"
HOST_SHUTDOWN = "host_shutdown"
AGENT_UPDATE = "agent_update"
OTEL_DEPLOY = "otel_deploy"


class BulkHostsBody(BaseModel):
    host_ids: List[str] = Field(min_length=1, max_length=1000)


# The per-host routes' own refusals, word for word.
_DENIED: Dict[SecurityRoles, Callable[[], str]] = {
    SecurityRoles.REBOOT_HOST: lambda: _(
        "Permission denied: REBOOT_HOST role required"
    ),
    SecurityRoles.SHUTDOWN_HOST: lambda: _(
        "Permission denied: SHUTDOWN_HOST role required"
    ),
    SecurityRoles.UPDATE_AGENT: lambda: _(
        "Permission denied: UPDATE_AGENT role required"
    ),
    SecurityRoles.DEPLOY_OPENTELEMETRY: lambda: _(
        "Permission denied: DEPLOY_OPENTELEMETRY role required"
    ),
}


def _require(current_user, role: SecurityRoles) -> None:
    if not current_user.has_role(role):
        raise HTTPException(status_code=403, detail=_DENIED[role]())


def _skip(host_id: str, fqdn: Optional[str], reason: str) -> Dict[str, Any]:
    return {"host_id": host_id, "fqdn": fqdn, "reason": reason}


def _tenant_hosts(
    db: Session, host_ids: List[str]
) -> Tuple[List[models.Host], List[Dict[str, Any]]]:
    """The named hosts of the active tenant, in the order asked (each once),
    and the rest skipped as not found -- another tenant's host included."""
    wanted: Dict[str, uuid.UUID] = {}
    skipped = []
    for host_id in dict.fromkeys(host_ids):
        try:
            wanted[host_id] = uuid.UUID(str(host_id))
        except ValueError:
            skipped.append(_skip(host_id, None, error_host_not_found()))
    found = {}
    if wanted:
        rows = db.query(models.Host).filter(models.Host.id.in_(list(wanted.values())))
        found = {row.id: row for row in rows.all()}
    hosts = []
    for host_id, key in wanted.items():
        if key in found:
            hosts.append(found[key])
        else:
            skipped.append(_skip(host_id, None, error_host_not_found()))
    return hosts, skipped


def _run(  # pylint: disable=too-many-arguments
    db: Session,
    current_user,
    body: BulkHostsBody,
    *,
    kind: str,
    send: Callable[[models.Host], Optional[str]],
) -> Dict[str, Any]:
    """Hold the request for a second approver above the threshold, or call
    ``send`` for each host (None when sent, else why not) and commit once."""
    hosts, skipped = _tenant_hosts(db, body.host_ids)
    held = fleet_four_eyes.hold(
        db,
        current_user,
        kind=kind,
        host_ids=[str(host.id) for host in hosts],
        request={"host_ids": [str(host.id) for host in hosts]},
        name=None,
    )
    if held is not None:
        held["skipped"] = skipped
        return held
    sent = 0
    for host in hosts:
        why = send(host)
        if why:
            skipped.append(_skip(str(host.id), host.fqdn, why))
        else:
            sent += 1
    db.commit()
    return {"requested": len(body.host_ids), "sent": sent, "skipped": skipped}


def _queue(db: Session, current_user, host: models.Host, message, what: str) -> None:
    """Queue one host's command and its audit entry (committed by the caller),
    as the per-host route does."""
    queue_ops.enqueue_message(
        message_type="command",
        message_data=message,
        direction=QueueDirection.OUTBOUND,
        host_id=str(host.id),
        db=db,
    )
    AuditService.log(
        db=db,
        user_id=current_user.id,
        username=current_user.userid,
        action_type=ActionType.EXECUTE,
        entity_type=EntityType.HOST,
        entity_id=str(host.id),
        entity_name=host.fqdn,
        description=f"Requested {what} for host {host.fqdn}",
        result=Result.SUCCESS,
        details={"bulk": True},
        commit=False,
    )


@router.post("/hosts/reboot")
def reboot_hosts(
    body: BulkHostsBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Reboot the checked hosts; a host it is not safe to reboot (it may not
    boot) is skipped with the reason, as the per-host route refuses it."""
    _require(current_user, SecurityRoles.REBOOT_HOST)

    def send(host: models.Host) -> Optional[str]:
        why = reboot_safety.reason(host)
        if why:
            return why
        message = create_command_message(command_type="reboot_system", parameters={})
        _queue(db, current_user, host, message, "system reboot")
        return None

    return _run(db, current_user, body, kind=HOST_REBOOT, send=send)


@router.post("/hosts/shutdown")
def shutdown_hosts(
    body: BulkHostsBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Shut down the checked hosts."""
    _require(current_user, SecurityRoles.SHUTDOWN_HOST)

    def send(host: models.Host) -> Optional[str]:
        message = create_command_message(command_type="shutdown_system", parameters={})
        _queue(db, current_user, host, message, "system shutdown")

    return _run(db, current_user, body, kind=HOST_SHUTDOWN, send=send)


@router.post("/hosts/update-agent")
def update_agents(
    body: BulkHostsBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Ask the checked hosts' agents to update themselves."""
    _require(current_user, SecurityRoles.UPDATE_AGENT)

    def send(host: models.Host) -> Optional[str]:
        message = create_command_message(command_type="update_agent", parameters={})
        _queue(db, current_user, host, message, "agent update")

    return _run(db, current_user, body, kind=AGENT_UPDATE, send=send)


def _main_session() -> Session:
    """A session on the main database: the OpenTelemetry route reads the
    user, the Grafana settings and writes the audit entry there."""
    return sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )()


@router.post("/hosts/deploy-opentelemetry")
def deploy_opentelemetry_hosts(
    body: BulkHostsBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Deploy OpenTelemetry to the checked hosts, each through the per-host
    route's own checks (active, approved, supported, eligible, Grafana set
    up); a refused host is skipped with the route's reason."""
    _require(current_user, SecurityRoles.DEPLOY_OPENTELEMETRY)
    main = _main_session()

    def send(host: models.Host) -> Optional[str]:
        try:
            otel.deploy_opentelemetry(str(host.id), main, current_user.userid)
        except HTTPException as exc:
            return str(exc.detail)
        return None

    try:
        return _run(db, current_user, body, kind=OTEL_DEPLOY, send=send)
    finally:
        main.close()


def _register_kinds() -> None:
    """Each bulk action as a four-eyes kind: approving runs the same route
    with the stored host list, as the approver."""
    for kind, role, route in (
        (HOST_REBOOT, SecurityRoles.REBOOT_HOST, reboot_hosts),
        (HOST_SHUTDOWN, SecurityRoles.SHUTDOWN_HOST, shutdown_hosts),
        (AGENT_UPDATE, SecurityRoles.UPDATE_AGENT, update_agents),
        (OTEL_DEPLOY, SecurityRoles.DEPLOY_OPENTELEMETRY, deploy_opentelemetry_hosts),
    ):
        fleet_four_eyes.register(
            kind,
            role=role,
            denied=_DENIED[role],
            perform=lambda db, user, request, route=route: route(
                BulkHostsBody(**request), db, user
            ),
        )


_register_kinds()
