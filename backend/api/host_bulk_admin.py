# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Approve, delete or refresh the hosts checked in the hosts grid, in ONE
request (ROADMAP 28.5, 2026-12-18).

As for reboot and shutdown (``host_bulk_operations``), the Hosts page used to
call the per-host route once per checked host, so four-eyes for fleet-wide
power never saw a fleet-wide request.  Each route takes the host ids, checks
the per-host route's role, keeps only the active tenant's hosts (any other id
is skipped as "Host not found") and runs each host through the per-host
route's own code.

Approve and delete are held above the tenant's threshold: approving pending
registrations admits machines to the fleet (each gets a client certificate,
the default repositories and package managers are queued to it), and
deleting hosts cannot be undone.  Refresh is not held: the five commands it
sends (OS version, hardware, update check, system info, virtualization
support) only make the agent report what it already has -- the agent itself
classes them as reads -- and the whole-fleet "refresh inventory" broadcast is
not held either.  Approving a held request performs the stored host list as
the approver; a host approved, rejected or deleted since is skipped.
"""

from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.api.host_approval import approve_pending
from backend.api.host_bulk_operations import (
    BulkHostsBody,
    _run,
    _skip,
    _tenant_hosts,
)
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import fleet_four_eyes, host_removal
from backend.websocket.messages import create_command_message
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

router = APIRouter(dependencies=[Depends(JWTBearer())])
queue_ops = QueueOperations()

# Request kinds (at most 16 characters: the column's width).
HOST_APPROVE = "host_approve"
HOST_DELETE = "host_delete"

# What the Hosts page's "Refresh" asks each host for, as the four per-host
# routes it used to call do (request-os-update, request-hardware-update,
# request-updates-check, request-system-info).
REFRESH_COMMANDS = (
    "update_os_version",
    "update_hardware",
    "check_updates",
    "get_system_info",
    "check_virtualization_support",
)

# The per-host routes' own refusals, word for word.
_DENIED: Dict[SecurityRoles, Callable[[], str]] = {
    SecurityRoles.APPROVE_HOST_REGISTRATION: lambda: _(
        "Permission denied: APPROVE_HOST_REGISTRATION role required"
    ),
    SecurityRoles.DELETE_HOST: lambda: _(
        "Permission denied: DELETE_HOST role required"
    ),
}


def _require(current_user, role: SecurityRoles) -> None:
    if not current_user.has_role(role):
        raise HTTPException(status_code=403, detail=_DENIED[role]())


@router.post("/hosts/approve")
def approve_hosts(
    body: BulkHostsBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Approve the checked pending registrations; a host no longer pending
    is skipped with the per-host route's reason."""
    _require(current_user, SecurityRoles.APPROVE_HOST_REGISTRATION)

    def send(host: models.Host) -> Optional[str]:
        if host.approval_status != "pending":
            return _("Host is not in pending status")
        approve_pending(db, host, current_user)
        return None

    return _run(db, current_user, body, kind=HOST_APPROVE, send=send)


@router.post("/hosts/delete")
def delete_hosts(
    body: BulkHostsBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Delete the checked hosts, each as DELETE /host/{id} does."""
    _require(current_user, SecurityRoles.DELETE_HOST)

    def send(host: models.Host) -> Optional[str]:  # pylint: disable=useless-return
        host_removal.remove_host(db, host, current_user.userid, current_user.id)
        return None  # no refusal: _run counts it as sent

    return _run(db, current_user, body, kind=HOST_DELETE, send=send)


@router.post("/hosts/refresh")
def refresh_hosts(
    body: BulkHostsBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),  # pylint: disable=unused-argument
) -> Dict[str, Any]:
    """Ask the checked hosts to report their data again (never held, see
    the module docstring).  Like the per-host routes it needs a sign-in but
    no role; a host not approved is skipped with their reason."""
    hosts, skipped = _tenant_hosts(db, body.host_ids)
    sent = 0
    for host in hosts:
        if host.approval_status != "approved":
            skipped.append(_skip(str(host.id), host.fqdn, _("Host is not approved")))
            continue
        for command in REFRESH_COMMANDS:
            queue_ops.enqueue_message(
                message_type="command",
                message_data=create_command_message(
                    command_type=command, parameters={}
                ),
                direction=QueueDirection.OUTBOUND,
                host_id=str(host.id),
                db=db,
            )
        sent += 1
    db.commit()
    return {"requested": len(body.host_ids), "sent": sent, "skipped": skipped}


def _register_kinds() -> None:
    """Approve and delete as four-eyes kinds: approving the request runs
    the same route with the stored host list, as the approver."""
    for kind, role, route in (
        (HOST_APPROVE, SecurityRoles.APPROVE_HOST_REGISTRATION, approve_hosts),
        (HOST_DELETE, SecurityRoles.DELETE_HOST, delete_hosts),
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
