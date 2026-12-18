# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power (ROADMAP 28.5, Enterprise ``backup_ops_engine``).

With the tenant's setting on (off by default -- a one-admin site must never be
locked out of its own fleet), a command aimed at MORE hosts at once than the
tenant's threshold (default 10) is held until a second person holding the
action's own role approves it.  A single-host action is never held.

It is the backup four-eyes machinery (``backup_four_eyes``), not a second
queue: each fleet action registers a request KIND there, the request is a
``backup_restore_request`` row with no ``host_id``, and the approvals card
lists it beside the restores.  The row's ``body`` is the normalized request
exactly as asked (the host list resolved when it was asked, never again);
approving it performs exactly that, as the approver, through the same code
the unheld action runs.  The requester can only withdraw it, a request no one
decides expires as a restore request does, and asking, approving, rejecting
and withdrawing are each audited.

The engine decides (``fleet_needs_approval``); without it nothing is held.
"""

import contextvars
import json
from typing import Any, Callable, Dict, Iterable, Optional

from sqlalchemy.orm import Session

from backend.config import settings_service
from backend.i18n import _
from backend.services import backup_four_eyes as four_eyes
from backend.services.audit_service import ActionType, AuditService, EntityType

SETTING = "fleet_four_eyes"
HOSTS_SETTING = "fleet_four_eyes_hosts"
DEFAULT_HOSTS = 10
MAX_HOSTS = 100000

# Request kinds (at most 16 characters: the column's width).
FLEET_COMMAND = "fleet_command"
FLEET_SHELL = "fleet_shell"
UPDATE_RUN = "update_run"
OS_UPGRADE = "os_upgrade"
CONFIG_JOB = "config_job"
UPGRADE_PROFILE = "upgrade_profile"
PM_REPAIR = "pm_repair"
ANTIVIRUS = "antivirus_deploy"
BACKUP_EQUIP = "backup_equip"
SMART_INSTALL = "smart_install"
CLOCK_RESYNC = "clock_resync"

FLEET_KINDS: set = set()

# Set while an approved request is performed, so the action it calls is not
# held a second time.
_APPROVING: contextvars.ContextVar = contextvars.ContextVar(
    "fleet_four_eyes_approving", default=False
)


def _get(name: str):
    tenant_id = four_eyes._tenant()  # pylint: disable=protected-access
    if tenant_id:
        return settings_service.get_tenant_setting(tenant_id, name)
    return settings_service.get_setting(name)


def _set(name: str, value) -> None:
    tenant_id = four_eyes._tenant()  # pylint: disable=protected-access
    if tenant_id:
        settings_service.set_tenant_setting(tenant_id, name, value)
    else:
        settings_service.set_setting(name, value)


def clamp_hosts(value) -> int:
    """A threshold within 1..MAX_HOSTS, else the default."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return DEFAULT_HOSTS
    return max(1, min(MAX_HOSTS, number))


def enabled() -> bool:
    """The tenant's setting (off unless turned on)."""
    return _get(SETTING) is True


def threshold() -> int:
    """How many hosts at once go ahead without a second approver."""
    value = _get(HOSTS_SETTING)
    return DEFAULT_HOSTS if value is None else clamp_hosts(value)


def settings() -> Dict[str, Any]:
    return {"enabled": enabled(), "hosts": threshold()}


def set_settings(on: bool, hosts: int) -> None:
    _set(SETTING, bool(on))
    _set(HOSTS_SETTING, clamp_hosts(hosts))


def host_count(host_ids: Iterable) -> int:
    """The distinct hosts a request is aimed at."""
    return len({str(host_id) for host_id in host_ids})


def needs_approval(eng, hosts: int) -> bool:
    """The engine's rule; an engine from before fleet four-eyes holds by the
    same rule here (the restore kinds' fallback does the same)."""
    if hosts <= 1:
        return False  # one host is never held, whatever anything says
    on, limit = enabled(), threshold()
    if hasattr(eng, "fleet_needs_approval"):
        return eng.fleet_needs_approval(on, hosts, limit) is True
    return on and hosts > limit


def _audit(db: Session, user, description: str, details: Dict[str, Any]) -> None:
    AuditService.log(
        db=db,
        user_id=getattr(user, "id", None),
        username=getattr(user, "userid", None),
        action_type=ActionType.EXECUTE,
        entity_type=EntityType.HOST,
        entity_name=f"{details.get('hosts')} hosts",
        description=description,
        details=details,
        commit=False,
    )


def hold(  # pylint: disable=too-many-arguments
    db: Session,
    current_user,
    *,
    kind: str,
    host_ids: Iterable,
    request: Dict[str, Any],
    name: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Hold this fleet-wide request for a second approver, or None to go
    ahead now.  ``request`` is what approving it will perform, exactly (it
    must name its hosts); ``name`` is a short description for the card."""
    if _APPROVING.get():
        return None
    eng = four_eyes.engine()
    if eng is None:
        return None
    hosts = host_count(host_ids)
    if not needs_approval(eng, hosts):
        return None
    payload = {"name": name, "hosts": hosts, "request": request}
    row = four_eyes.store_request(db, current_user, None, kind=kind, payload=payload)
    _audit(
        db,
        current_user,
        "Fleet-wide command requested; waits for a second approver",
        {"request_id": str(row.id), "kind": kind, **payload},
    )
    db.commit()
    return {
        "status": four_eyes.AWAITING,
        "request_id": str(row.id),
        "kind": kind,
        "hosts": hosts,
        "message": _(
            "This action is aimed at {count} hosts and waits for a second "
            "person to approve it"
        ).format(count=hosts),
    }


def _performer(kind: str, perform: Callable[..., Dict[str, Any]]):
    def run(db: Session, current_user, request, _host) -> Dict[str, Any]:
        body = json.loads(request.body)
        token = _APPROVING.set(True)
        try:
            result = perform(db, current_user, body["request"])
        finally:
            _APPROVING.reset(token)
        _audit(
            db,
            current_user,
            "Fleet-wide command approved and sent",
            {
                "request_id": str(request.id),
                "kind": kind,
                "requested_by": request.requested_by,
                "approved_by": current_user.userid,
                "name": body.get("name"),
                "hosts": body.get("hosts"),
                "request": body["request"],
            },
        )
        return {"id": None, "status": "approved", "kind": kind, "result": result}

    return run


def register(
    kind: str,
    *,
    role: str,
    denied: Callable[[], str],
    perform: Callable[..., Dict[str, Any]],
) -> None:
    """A fleet-wide action as a four-eyes kind: ``role`` is the role the
    action itself needs (the approver must hold it too), ``denied`` its
    refusal text, ``perform(db, user, request)`` the action, run with the
    stored request when approved."""
    FLEET_KINDS.add(kind)
    four_eyes.register(
        kind,
        four_eyes.Kind(
            role=role,
            perform=_performer(kind, perform),
            refusals={
                "no_role": denied,
                "own_request": lambda: _(
                    "A fleet-wide command you asked for must be approved by "
                    "someone else"
                ),
                "expired": lambda: _(
                    "This fleet-wide command request has expired; ask for it again"
                ),
                "not_pending": lambda: _("This request has already been decided"),
                "not_requester": lambda: _(
                    "Only the person who asked for this command can withdraw it"
                ),
            },
            rejected="Fleet-wide command request rejected",
            withdrawn="Fleet-wide command request withdrawn",
        ),
    )
