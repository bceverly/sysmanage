# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power: scheduled runs (ROADMAP 28.5, Bryan's
decision 2026-12-18 -- "approve the schedule").

A schedule that fires on its own -- a configuration job template with a
schedule, an upgrade profile that applies updates by itself, a configuration
profile assignment with a schedule (Bryan, 2026-12-21) -- is approved
once, when its targets resolve to more hosts than the tenant's threshold.
After that its runs go ahead unheld.  What was approved is a fingerprint of
the targets, the content and the schedule; a change to any of them needs a
new approval.  Until then the runs that come due are skipped (the schedule
moves on) and a request waits on the Backups page.

The approval lives in ``fleet_schedule_approval`` (one row per schedule, in
the tenant database), so every server worker sees it.
"""

import hashlib
import json
import logging
from types import SimpleNamespace
from typing import Any, Callable, Dict, Optional

from fastapi import HTTPException

from backend.i18n import _
from backend.persistence import models
from backend.security.roles import SecurityRoles
from backend.services import backup_four_eyes as four_eyes
from backend.services import fleet_four_eyes

logger = logging.getLogger(__name__)

JOB_TEMPLATE = "sched_cfg_job"
UPGRADE_PROFILE = "sched_upd_prof"
# A configuration profile assigned to a host, a tag or a site on a schedule
# (Bryan, 2026-12-21: hold the schedule when it is made or changed, not each
# run).
ASSIGNMENT = "sched_cfg_assign"
# Requested by the scheduler itself (the targets grew past the threshold
# after the schedule was saved, or the threshold was lowered).
SCHEDULER = "scheduler"


def fingerprint(parts: Dict[str, Any]) -> str:
    text = json.dumps(parts, sort_keys=True, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --- what a schedule is ---------------------------------------------------------


def _template_parts(db, template) -> Optional[Dict[str, Any]]:
    profile = db.get(models.ConfigProfile, template.profile_id)
    inventory = db.get(models.ConfigInventory, template.inventory_id)
    if profile is None or inventory is None:
        return None
    members = sorted(
        f"{m.host_id or ''}|{m.tag_id or ''}|{m.site_id or ''}"
        for m in db.query(models.ConfigInventoryMember).filter(
            models.ConfigInventoryMember.inventory_id == inventory.id
        )
    )
    return {
        "profile_id": str(profile.id),
        "profile_version": profile.version,
        "profile_content": hashlib.sha256(
            (profile.content or "").encode("utf-8")
        ).hexdigest(),
        "inventory_id": str(inventory.id),
        "all_hosts": bool(inventory.all_hosts),
        "members": members,
        "check_mode": bool(template.check_mode),
        "concurrency": template.concurrency,
        "timeout_seconds": template.timeout_seconds,
        "schedule": template.schedule,
    }


def _template_hosts(db, template) -> int:
    # pylint: disable-next=import-outside-toplevel
    from backend.services import config_mgmt_fleet as fleet  # noqa: PLC0415

    inventory = db.get(models.ConfigInventory, template.inventory_id)
    return 0 if inventory is None else len(fleet.resolve_hosts(db, inventory))


def _profile_parts(db, profile) -> Dict[str, Any]:
    # pylint: disable=import-outside-toplevel
    from backend.services import auto_update_rollout  # noqa: PLC0415
    from backend.services import auto_update_runner  # noqa: PLC0415

    host_ids = auto_update_runner.profile_host_ids(db, [profile.id])
    policy = auto_update_runner.profile_dict(
        profile, sorted(host_ids.get(str(profile.id), []))
    )
    stages = [
        {k: v for k, v in stage.to_dict().items() if k != "id"}
        for stage in auto_update_rollout.stage_rows(db, profile.id)
    ]
    return {
        **policy,
        "cron": profile.cron,
        "rollout_enabled": bool(profile.rollout_enabled),
        "rollout_max_failure_pct": profile.rollout_max_failure_pct or 0,
        "stages": stages,
    }


def _profile_hosts(db, profile) -> int:
    # pylint: disable-next=import-outside-toplevel
    from backend.services import auto_update_runner  # noqa: PLC0415

    return len(auto_update_runner.profile_hosts(db, profile))


def _assignment_parts(db, assignment) -> Optional[Dict[str, Any]]:
    profile = db.get(models.ConfigProfile, assignment.profile_id)
    if profile is None:
        return None
    return {
        "profile_id": str(profile.id),
        "profile_version": profile.version,
        "profile_content": hashlib.sha256(
            (profile.content or "").encode("utf-8")
        ).hexdigest(),
        "host_id": str(assignment.host_id or ""),
        "tag_id": str(assignment.tag_id or ""),
        "site_id": str(assignment.site_id or ""),
        "check_mode": bool(assignment.check_mode),
        "schedule": assignment.schedule,
    }


def _assignment_hosts(db, assignment) -> int:
    # pylint: disable-next=import-outside-toplevel
    from backend.services import config_mgmt_assignment_tick as tick  # noqa: PLC0415

    return len(tick.hosts_for(db, assignment))


def _assignment_name(db, assignment) -> str:
    profile = db.get(models.ConfigProfile, assignment.profile_id)
    return getattr(profile, "name", None) or str(assignment.profile_id)


_LOADERS: Dict[str, Callable] = {
    JOB_TEMPLATE: lambda db, oid: db.get(models.ConfigJobTemplate, _uuid(oid)),
    UPGRADE_PROFILE: lambda db, oid: db.get(models.UpgradeProfile, _uuid(oid)),
    ASSIGNMENT: lambda db, oid: db.get(models.ConfigProfileAssignment, _uuid(oid)),
}
_PARTS: Dict[str, Callable] = {
    JOB_TEMPLATE: _template_parts,
    UPGRADE_PROFILE: _profile_parts,
    ASSIGNMENT: _assignment_parts,
}
_HOSTS: Dict[str, Callable] = {
    JOB_TEMPLATE: _template_hosts,
    UPGRADE_PROFILE: _profile_hosts,
    ASSIGNMENT: _assignment_hosts,
}


def _name(db, kind: str, row) -> str:
    """What the approvals list calls the schedule (an assignment has no name
    of its own: its profile's)."""
    if kind == ASSIGNMENT:
        return _assignment_name(db, row)
    return row.name


def _uuid(value):
    import uuid  # pylint: disable=import-outside-toplevel

    return uuid.UUID(str(value))


def current_fingerprint(db, kind: str, row) -> Optional[str]:
    parts = _PARTS[kind](db, row)
    return None if parts is None else fingerprint(parts)


# --- approvals ------------------------------------------------------------------


def approved(db, kind: str, object_id, print_: str) -> bool:
    row = (
        db.query(models.FleetScheduleApproval)
        .filter(
            models.FleetScheduleApproval.kind == kind,
            models.FleetScheduleApproval.object_id == str(object_id),
        )
        .first()
    )
    return row is not None and row.fingerprint == print_


def _pending(db, kind: str, object_id, print_: str):
    rows = (
        db.query(models.BackupRestoreRequest)
        .filter(
            models.BackupRestoreRequest.kind == kind,
            models.BackupRestoreRequest.status == "pending",
        )
        .all()
    )
    for row in rows:
        try:
            asked = json.loads(row.body)["request"]
        except (TypeError, ValueError, KeyError):
            continue
        if asked.get("object_id") == str(object_id) and asked.get("fingerprint") == (
            print_
        ):
            return row
    return None


def _answer(row, hosts: int) -> Dict[str, Any]:
    return {
        "status": four_eyes.AWAITING,
        "request_id": str(row.id),
        "kind": row.kind,
        "hosts": hosts,
        "message": _(
            "This schedule runs on {count} hosts, so its runs wait until a "
            "second person approves it"
        ).format(count=hosts),
    }


def _needs(db, kind: str, row) -> Optional[tuple]:
    """``(fingerprint, hosts)`` when this schedule needs an approval it does
    not have; None when its runs may go ahead."""
    eng = four_eyes.engine()
    if eng is None:
        return None
    hosts = _HOSTS[kind](db, row)
    if not fleet_four_eyes.needs_approval(eng, hosts):
        return None
    print_ = current_fingerprint(db, kind, row)
    if print_ is None or approved(db, kind, row.id, print_):
        return None
    return print_, hosts


def _ask(db, kind: str, row, user, print_: str, hosts: int):
    """The pending request for this schedule as it is now (one per
    fingerprint); stored and audited if there was none."""
    existing = _pending(db, kind, row.id, print_)
    if existing is not None:
        return existing
    payload = {
        "name": _name(db, kind, row),
        "hosts": hosts,
        "request": {"object_id": str(row.id), "fingerprint": print_},
    }
    stored = four_eyes.store_request(db, user, None, kind=kind, payload=payload)
    fleet_four_eyes._audit(  # pylint: disable=protected-access
        db,
        user,
        "Schedule aimed at many hosts; its runs wait for a second approver",
        {"request_id": str(stored.id), "kind": kind, **payload},
    )
    db.commit()
    return stored


def on_saved(db, kind: str, row, current_user) -> Optional[Dict[str, Any]]:
    """A schedule was created or changed (and committed).  The answer to add
    to the response when its runs wait for approval, else None."""
    if not _runs_by_itself(kind, row):
        return None
    needed = _needs(db, kind, row)
    if needed is None:
        return None
    print_, hosts = needed
    return _answer(_ask(db, kind, row, current_user, print_, hosts), hosts)


def may_run(db, kind: str, row) -> bool:
    """For the scheduler: may this firing go ahead?  When it may not, a
    request waits for approval (made now if there is none)."""
    needed = _needs(db, kind, row)
    if needed is None:
        return True
    print_, hosts = needed
    # Whoever last changed it, else whoever made it: they may not approve it.
    requester = (
        getattr(row, "updated_by", None)
        or getattr(row, "created_by", None)
        or SCHEDULER
    )
    _ask(db, kind, row, SimpleNamespace(id=None, userid=requester), print_, hosts)
    logger.info(
        "Schedule %s %s waits for a second approver; this run is skipped",
        kind,
        row.id,
    )
    return False


def on_profile_changed(db, profile, current_user) -> Optional[Dict[str, Any]]:
    """A profile's content changed (and was committed): every schedule that
    runs it -- assignments and job templates -- asks again now, with the
    person who changed it as the requester, so they cannot approve their own
    change.  The first answer to add to the response, else None."""
    first = None
    for kind, model in (
        (ASSIGNMENT, models.ConfigProfileAssignment),
        (JOB_TEMPLATE, models.ConfigJobTemplate),
    ):
        rows = db.query(model).filter(model.profile_id == profile.id).all()
        for row in rows:
            answer = on_saved(db, kind, row, current_user)
            first = first or answer
    return first


def _runs_by_itself(kind: str, row) -> bool:
    if kind in (JOB_TEMPLATE, ASSIGNMENT):
        return bool(row.enabled) and bool(row.schedule)
    return bool(row.enabled) and bool(row.auto_apply)


# --- the four-eyes kinds ----------------------------------------------------------


def _performer(kind: str):
    def perform(db, current_user, request: Dict[str, Any]) -> Dict[str, Any]:
        row = _LOADERS[kind](db, request["object_id"])
        if row is None or current_fingerprint(db, kind, row) != request["fingerprint"]:
            raise HTTPException(
                status_code=409,
                detail=_(
                    "The schedule changed after this approval was asked for; "
                    "the changed schedule waits for its own approval"
                ),
            )
        stored = (
            db.query(models.FleetScheduleApproval)
            .filter(
                models.FleetScheduleApproval.kind == kind,
                models.FleetScheduleApproval.object_id == str(row.id),
            )
            .first()
        )
        if stored is None:
            stored = models.FleetScheduleApproval(kind=kind, object_id=str(row.id))
            db.add(stored)
        stored.fingerprint = request["fingerprint"]
        stored.approved_by = current_user.userid
        stored.approved_at = four_eyes.jobs.now()
        db.commit()
        return {"object_id": str(row.id), "name": _name(db, kind, row)}

    return perform


fleet_four_eyes.register(
    JOB_TEMPLATE,
    role=SecurityRoles.RUN_SCRIPT,
    denied=lambda: _("Permission denied: RUN_SCRIPT role required"),
    perform=_performer(JOB_TEMPLATE),
    approved=fleet_four_eyes.SCHEDULE_APPROVED,
    expired=fleet_four_eyes.SCHEDULE_EXPIRED,
)
fleet_four_eyes.register(
    ASSIGNMENT,
    role=SecurityRoles.RUN_SCRIPT,
    denied=lambda: _("Permission denied: RUN_SCRIPT role required"),
    perform=_performer(ASSIGNMENT),
    approved=fleet_four_eyes.SCHEDULE_APPROVED,
    expired=fleet_four_eyes.SCHEDULE_EXPIRED,
)
fleet_four_eyes.register(
    UPGRADE_PROFILE,
    role=SecurityRoles.APPLY_SOFTWARE_UPDATE,
    denied=lambda: _("Permission denied: APPLY_SOFTWARE_UPDATE role required"),
    perform=_performer(UPGRADE_PROFILE),
    approved=fleet_four_eyes.SCHEDULE_APPROVED,
    expired=fleet_four_eyes.SCHEDULE_EXPIRED,
)
