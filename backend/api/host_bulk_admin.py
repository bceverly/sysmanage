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

Delete is held above the tenant's threshold: deleting hosts cannot be undone.
Approve is never held and never counted, as approving one host is not
(Bryan, 2026-12-21): a newly approved host is sent only what it is set up to
get (its approval notice, default repositories, package managers and
mirrors), the system's doing, not the approver's.  It was held as kind
``host_approve`` from 2026-12-18; a request of that kind still pending in a
database can still be approved (it approves the hosts it names that are
still pending), rejected or withdrawn, and expires as any other.

Refresh is not held: the five commands it sends (OS version, hardware,
update check, system info, virtualization support) only make the agent
report what it already has -- the agent itself classes them as reads -- and
the whole-fleet "refresh inventory" broadcast is not held either.  Approving
a held request performs the stored host list as the approver; a host
approved, rejected or deleted since is skipped.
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
from backend.services import (
    agent_capability_service,
    fleet_four_eyes,
    fleet_rate_hold,
    host_removal,
)
from backend.websocket.messages import create_command_message
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

router = APIRouter(dependencies=[Depends(JWTBearer())])
queue_ops = QueueOperations()

# Request kinds (at most 16 characters: the column's width).  HOST_APPROVE is
# no longer held; the kind stays registered only so a request of it made
# before 2026-12-21 and still pending can be decided.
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
    is skipped with the per-host route's reason.  Never held or counted by
    four-eyes (see the module docstring)."""
    _require(current_user, SecurityRoles.APPROVE_HOST_REGISTRATION)
    return _approve_pending_hosts(db, current_user, body)


def _approve_pending_hosts(db: Session, current_user, body: BulkHostsBody):
    """Approve each still-pending host of ``body`` as ``current_user``, as
    the system: what approving sends a host is neither counted against the
    approver nor held (``fleet_rate_hold.as_system``, as ``approve_host``)."""
    hosts, skipped = _tenant_hosts(db, body.host_ids)
    sent = 0
    with fleet_rate_hold.as_system():
        for host in hosts:
            if host.approval_status != "pending":
                skipped.append(
                    _skip(str(host.id), host.fqdn, _("Host is not in pending status"))
                )
                continue
            approve_pending(db, host, current_user)
            sent += 1
        db.commit()
    return {"requested": len(body.host_ids), "sent": sent, "skipped": skipped}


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
            # A command this host's agent says it cannot run is left out:
            # its refusal used to fail the whole fleet refresh (2026-12-27).
            if agent_capability_service.host_supports(host, command) is False:
                continue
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


def _approve_held(db: Session, current_user, request: Dict[str, Any]):
    """A ``host_approve`` request held before 2026-12-21 and approved now:
    the hosts it names that are still pending are approved, never held."""
    return _approve_pending_hosts(db, current_user, BulkHostsBody(**request))


def _register_kinds() -> None:
    """Delete as a four-eyes kind: approving the request runs the same
    route with the stored host list, as the approver.  ``host_approve`` is
    registered only so a request of it still pending can be decided."""
    fleet_four_eyes.register(
        HOST_APPROVE,
        role=SecurityRoles.APPROVE_HOST_REGISTRATION,
        denied=_DENIED[SecurityRoles.APPROVE_HOST_REGISTRATION],
        perform=_approve_held,
    )
    fleet_four_eyes.register(
        HOST_DELETE,
        role=SecurityRoles.DELETE_HOST,
        denied=_DENIED[SecurityRoles.DELETE_HOST],
        perform=lambda db, user, request: delete_hosts(
            BulkHostsBody(**request), db, user
        ),
    )


_register_kinds()
