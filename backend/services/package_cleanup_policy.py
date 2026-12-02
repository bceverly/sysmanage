# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Fleet cleanup policies, rolled out fleet by fleet (ROADMAP 27.8 S5, Pro+).

A policy cleans up a host group (a tag, or every host) on its schedule.
When it fires it starts a rollout: its fleets (tags, in order, the first the
canary; hosts in no fleet go last) go one at a time.  For each host of the
current fleet:

  1. a PLAN is asked of the agent with the policy's options (never-remove
     list, orphans, caches) and protections (``kernel_boots.protected``,
     plus the policy's keep-N -- which can only keep more).  A plan removes
     nothing and is not held by maintenance windows;
  2. from the plan the engine chooses what the policy removes
     (``cleanup_approve``: its never-remove list and orphans switch on top
     of what the agent keeps); in apply mode an APPLY of exactly that list
     is queued -- an ordinary package_cleanup apply, held by the host's
     maintenance window like any change, re-simulated by the agent and
     refused if anything else would go.  An agent that predates the
     policy options still removes only the approved list;
  3. the fleet passes the engine's gate (``cleanup_gate``) only once every
     host that cleaned up is proven: its boot path intact (the agent's own
     check after removal), still reporting, its running kernel proven by a
     boot.  A broken boot path or a host gone silent halts the rollout at
     once; failures over the policy's share halt it once the fleet is done.
     Then the fleet's soak time, then the next fleet.

Report-only policies stop after step 1: the plans are the fleet report of
reclaimable space, and nothing is removed.  The decisions are the
``automation_engine``'s; this module reads and writes the database.
"""

import copy
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm.attributes import flag_modified

from backend.i18n import _
from backend.persistence import models
from backend.services import kernel_boots, package_cleanup
from backend.services.audit_service import ActionType, AuditService, EntityType, Result

logger = logging.getLogger(__name__)

RUNNING = "running"
HALTED = "halted"
COMPLETED = "completed"
CANCELED = "canceled"
OPEN = (RUNNING, HALTED)
POLICY_GONE = "policy_deleted"
TRIGGER = "policy"
ACTOR = "cleanup policy"
# A plan that never came back (an agent offline for days) no longer holds
# its fleet: it counts as failed.
PLAN_TIMEOUT = timedelta(hours=24)


def now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def aligned(eng) -> bool:
    """Does this engine know cleanup policies (27.8 S5)?"""
    return eng is not None and hasattr(eng, "cleanup_gate")


def _iso(value):
    return value.isoformat() if value else None


def _parse(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value)).replace(tzinfo=None)
    except ValueError:
        return None


def _naive(value: Optional[datetime]) -> Optional[datetime]:
    if value is not None and value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def next_run(eng, cron: str, now: datetime) -> Optional[datetime]:
    """The policy's next firing after ``now`` (naive UTC)."""
    return _naive(eng.next_run_from_cron(cron, now))


def policy_options(row) -> Dict[str, Any]:
    """A policy's settings as the engine reads them."""
    return {
        "name": row.name, "mode": row.mode or "apply",
        "keep_kernels": row.keep_kernels or 2,
        "remove_orphans": bool(row.remove_orphans),
        "clean_caches": bool(row.clean_caches),
        "never_remove": list(row.never_remove or []),
        "max_failure_pct": row.max_failure_pct or 0,
    }  # fmt: skip


def _audit(db, rollout, description, username=None, details=None) -> None:
    AuditService.log(
        db=db, action_type=ActionType.EXECUTE, entity_type=EntityType.UPDATE_POLICY,
        entity_id=str(rollout.id), entity_name=rollout.policy_name,
        description=description, result=Result.SUCCESS,
        username=username or ACTOR, details=details, commit=False,
    )  # fmt: skip


def _save(rollout, stages, now) -> None:
    rollout.stages = stages
    rollout.updated_at = now
    flag_modified(rollout, "stages")


def open_rollout(db, policy_id) -> Optional[models.PackageCleanupRollout]:
    rollouts = models.PackageCleanupRollout
    return (
        db.query(rollouts)
        .filter(rollouts.policy_id == policy_id, rollouts.status.in_(OPEN))
        .first()
    )


def covered_hosts(db, row) -> List[models.Host]:
    """The approved hosts the policy covers: its tag's, or every one."""
    query = db.query(models.Host).filter(models.Host.approval_status == "approved")
    if row.tag_id is not None:
        query = query.join(models.HostTag, models.HostTag.host_id == models.Host.id)
        query = query.filter(models.HostTag.tag_id == row.tag_id)
    return query.order_by(models.Host.fqdn).all()


def _tag_ids(db, host_ids) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    if not host_ids:
        return out
    for host_id, tag_id in (
        db.query(models.HostTag.host_id, models.HostTag.tag_id)
        .filter(models.HostTag.host_id.in_(list(host_ids)))
        .all()
    ):
        out.setdefault(str(host_id), []).append(str(tag_id))
    return out


# ---------------------------------------------------------------------------
# starting a rollout, firing a fleet
# ---------------------------------------------------------------------------


def start(
    db, eng, row, now, triggered_by=None
) -> Optional[models.PackageCleanupRollout]:
    """The policy fired: start its rollout, or nothing while one is open."""
    if open_rollout(db, row.id) is not None:
        return None
    hosts = covered_hosts(db, row)
    tags = _tag_ids(db, [h.id for h in hosts])
    stages = eng.rollout_assign(
        [{"id": str(h.id), "tag_ids": tags.get(str(h.id), [])} for h in hosts],
        [dict(s) for s in row.stages or []],
    )
    for stage in stages:
        stage.update(status="pending", started_at=None, finished_at=None)
    options = policy_options(row)
    rollout = models.PackageCleanupRollout(
        id=uuid.uuid4(), policy_id=row.id, policy_name=row.name,
        mode=options["mode"], options=options, status=RUNNING, stage_index=0,
        stages=stages, triggered_by=triggered_by, started_at=now, updated_at=now,
    )  # fmt: skip
    db.add(rollout)
    db.flush()
    _audit(
        db, rollout,
        _("Cleanup policy '%(policy)s' started: %(count)d fleet(s), %(hosts)d host(s)")
        % {"policy": row.name, "count": len(stages), "hosts": len(hosts)},
        username=triggered_by, details={"mode": options["mode"]},
    )  # fmt: skip
    advance(db, eng, rollout, now)
    return rollout


def _policy_args(eng, rollout, index) -> Dict[str, Any]:
    """What ``package_cleanup.request`` takes for one of this rollout's runs."""
    options = rollout.options or {}

    def keep(protected, installed):
        newest = sorted(installed or [], key=kernel_boots.version_key, reverse=True)
        return eng.cleanup_keep(protected, newest, options.get("keep_kernels") or 2)

    return {
        "keep": keep,
        "rollout": (rollout.id, index),
        "options": {"never_remove": list(options.get("never_remove") or []),
                    "orphans": bool(options.get("remove_orphans", True)),
                    "clean_caches": bool(options.get("clean_caches", False))},  # fmt: skip
    }


def _fire_stage(db, eng, rollout, index, now) -> None:
    """Ask every host of fleet ``index`` for its plan."""
    stages = copy.deepcopy(rollout.stages)
    stage = stages[index]
    ids = [uuid.UUID(h) for h in stage["host_ids"]]
    hosts = db.query(models.Host).filter(models.Host.id.in_(ids)).all() if ids else []
    stage["host_ids"] = [str(h.id) for h in hosts]  # deleted since: nothing to do
    stage.update(status=RUNNING, started_at=_iso(now), decided={})
    rollout.stage_index = index
    _save(rollout, stages, now)
    db.flush()
    args = _policy_args(eng, rollout, index)
    for host in hosts:
        package_cleanup.request(db, host, "plan", rollout.triggered_by,
                                trigger=TRIGGER, policy=args)  # fmt: skip


# ---------------------------------------------------------------------------
# a fleet's hosts: plan -> apply -> proven
# ---------------------------------------------------------------------------


def _runs(db, rollout_id, index) -> Dict[tuple, models.PackageCleanupRun]:
    """The latest plan and apply of each host in fleet ``index``."""
    runs = models.PackageCleanupRun
    latest: Dict[tuple, models.PackageCleanupRun] = {}
    for run in (
        db.query(runs)
        .filter(runs.rollout_id == rollout_id, runs.rollout_stage == index)
        .order_by(runs.created_at)
    ):
        latest[(str(run.host_id), run.mode)] = run
    return latest


def _decide(db, eng, rollout, index, stage, runs, now) -> None:
    """Each host whose plan is in: what the policy removes, and the apply."""
    decided = stage.setdefault("decided", {})
    args = None
    for host_id in stage["host_ids"]:
        plan = runs.get((host_id, "plan"))
        if host_id in decided or plan is None or plan.status != "planned":
            continue
        approved, held = eng.cleanup_approve(plan.packages or [], rollout.options or {})
        caches = bool((rollout.options or {}).get("clean_caches"))
        wanted = rollout.mode == "apply" and bool(approved or caches)
        decided[host_id] = {"approved": len(approved), "held": held[:200],
                            "apply": wanted}  # fmt: skip
        if not wanted:
            continue
        host = db.get(models.Host, uuid.UUID(host_id))
        if host is None:
            decided[host_id]["apply"] = False
            continue
        args = args or _policy_args(eng, rollout, index)
        package_cleanup.request(db, host, "apply", rollout.triggered_by,
                                trigger=TRIGGER, approved=approved, policy=args)  # fmt: skip


def _expire_plans(runs, now) -> None:
    for (_host, mode), run in runs.items():
        if (
            mode == "plan"
            and run.status == "queued"
            and run.created_at < now - PLAN_TIMEOUT
        ):
            run.status, run.completed_at = "failed", now
            run.error = "no_answer"


def _proven(db, host, apply_run) -> bool:
    """Has the host shown itself healthy since its cleanup: checked in after
    it, and running a kernel proven by its boot?"""
    if apply_run.completed_at is None or host.last_access is None:
        return False
    if host.last_access <= apply_run.completed_at:
        return False
    refusal, _keep = kernel_boots.protected(db, host, [])
    return refusal is None  # None: the running kernel is known and proven


def _host_fact(db, host_id, runs, decided) -> Dict[str, Any]:
    plan = runs.get((host_id, "plan"))
    apply_run = runs.get((host_id, "apply"))
    fact = {"host_id": host_id, "plan_status": plan.status if plan else None,
            "apply_wanted": bool((decided.get(host_id) or {}).get("apply")),
            "apply_status": apply_run.status if apply_run else None,
            "proven": False, "reporting": None}  # fmt: skip
    host = db.get(models.Host, uuid.UUID(host_id))
    if host is not None and apply_run is not None and apply_run.status == "done":
        fact["reporting"] = (host.status or "up") == "up"
        fact["proven"] = _proven(db, host, apply_run)
    return fact


def stage_facts(db, eng, rollout, index, now) -> Dict[str, Any]:
    """What the engine's gate needs about fleet ``index`` -- and, on the
    way, the applies for hosts whose plans have come in."""
    stages = copy.deepcopy(rollout.stages)
    stage = stages[index]
    runs = _runs(db, rollout.id, index)
    _expire_plans(runs, now)
    _decide(db, eng, rollout, index, stage, runs, now)
    _save(rollout, stages, now)
    db.flush()
    runs = _runs(db, rollout.id, index)
    decided = stage.get("decided") or {}
    return {
        "mode": rollout.mode,
        "hosts": [_host_fact(db, h, runs, decided) for h in stage["host_ids"]],
        "finished_at": _parse(stage.get("finished_at")),
        "soak_minutes": stage.get("soak_minutes") or 0,
        "max_failure_pct": (rollout.options or {}).get("max_failure_pct") or 0,
        "forced": bool(stage.get("forced")),
    }


# ---------------------------------------------------------------------------
# the gate between fleets
# ---------------------------------------------------------------------------


def _halt(db, rollout, index, gate, now) -> None:
    stages = copy.deepcopy(rollout.stages)
    stages[index].update(status=HALTED, counts=gate["counts"])
    rollout.status, rollout.halted_at = HALTED, now
    rollout.halt_reason = gate["reason"]
    rollout.halt_detail = {"stage": index, "culprits": gate["culprits"],
                           **{k: gate[k] for k in ("failure_pct", "max_failure_pct")
                              if k in gate}}  # fmt: skip
    _save(rollout, stages, now)
    _audit(
        db, rollout,
        _("Cleanup policy '%(policy)s' halted at fleet '%(fleet)s': %(reason)s")
        % {"policy": rollout.policy_name, "fleet": stages[index]["name"],
           "reason": gate["reason"]},
        details=rollout.halt_detail,
    )  # fmt: skip


def _note(rollout, index, gate, now, done=False) -> None:
    stages = copy.deepcopy(rollout.stages)
    stage = stages[index]
    stage["counts"] = gate["counts"]
    if done:
        stage["status"] = "done"
        stage["finished_at"] = stage.get("finished_at") or _iso(now)
    elif gate["action"] == "soak":
        stage["finished_at"] = stage.get("finished_at") or _iso(now)
        stage["soak_until"] = _iso(gate.get("until"))
    _save(rollout, stages, now)


def advance(db, eng, rollout, now) -> None:
    """Move ``rollout`` on as far as its fleets' health allows right now."""
    for _step in range(len(rollout.stages or []) + 1):
        if not rollout.stages:
            break
        index = rollout.stage_index
        if rollout.stages[index].get("status") == "pending":
            _fire_stage(db, eng, rollout, index, now)
        if not rollout.stages[index]["host_ids"]:
            gate = {"action": "advance", "reason": "empty", "counts": {"hosts": 0}}
        else:
            gate = eng.cleanup_gate(stage_facts(db, eng, rollout, index, now), now)
        if gate["action"] == "halt":
            _halt(db, rollout, index, gate, now)
            return
        if gate["action"] in ("wait", "soak"):
            _note(rollout, index, gate, now)
            return
        _note(rollout, index, gate, now, done=True)
        if index + 1 >= len(rollout.stages):
            break
        rollout.stage_index = index + 1
    rollout.status, rollout.completed_at = COMPLETED, now
    _audit(db, rollout, _("Cleanup policy '%(policy)s' completed")
           % {"policy": rollout.policy_name})  # fmt: skip


# ---------------------------------------------------------------------------
# the tick, and a person resuming or canceling
# ---------------------------------------------------------------------------


def tick(db, eng, now) -> Dict[str, int]:
    """Advance running rollouts, then fire due policies.  Never raises for
    one policy's sake."""
    summary = {"advanced": 0, "started": 0}
    if not aligned(eng):
        return summary
    rollouts = models.PackageCleanupRollout
    for rollout in db.query(rollouts).filter(rollouts.status == RUNNING).all():
        try:
            if rollout.policy_id and db.get(models.PackageCleanupPolicy,
                                             rollout.policy_id) is None:  # fmt: skip
                end(db, rollout, CANCELED, now, None, POLICY_GONE)
            else:
                advance(db, eng, rollout, now)
            db.commit()
            summary["advanced"] += 1
        except Exception:  # pylint: disable=broad-exception-caught
            db.rollback()
            logger.exception("Cleanup policy rollout %s failed to advance", rollout.id)
    policies = models.PackageCleanupPolicy
    due = (
        db.query(policies)
        .filter(policies.enabled.is_(True), policies.next_run.isnot(None),
                policies.next_run <= now)
        .all()
    )  # fmt: skip
    for row in due:
        try:
            if start(db, eng, row, now) is not None:
                summary["started"] += 1
            row.last_run = now
        except Exception:  # pylint: disable=broad-exception-caught
            db.rollback()
            logger.exception("Cleanup policy %s failed to fire", row.id)
        row.next_run = next_run(eng, row.cron, now)
        db.commit()
    return summary


def resume(db, rollout, username, reason, now) -> None:
    """Continue a halted rollout: its current fleet counts as done."""
    stages = copy.deepcopy(rollout.stages)
    stages[rollout.stage_index].update(forced=True, resumed_by=username,
                                       resume_reason=reason)  # fmt: skip
    rollout.status = RUNNING
    rollout.ended_by, rollout.end_reason = username, reason
    _save(rollout, stages, now)
    _audit(
        db, rollout,
        _("Cleanup policy '%(policy)s' resumed past fleet '%(fleet)s'")
        % {"policy": rollout.policy_name, "fleet": stages[rollout.stage_index]["name"]},
        username=username, details={"reason": reason, "halt_reason": rollout.halt_reason},
    )  # fmt: skip


def end(db, rollout, status, now, username, reason) -> None:
    """Cancel a rollout: no further fleet; applies already queued still go."""
    rollout.status, rollout.completed_at = status, now
    rollout.ended_by, rollout.end_reason = username, reason
    rollout.updated_at = now
    _audit(db, rollout, _("Cleanup policy '%(policy)s' canceled")
           % {"policy": rollout.policy_name}, username=username,
           details={"reason": reason})  # fmt: skip


def _host_row(host_id, hostname, runs, decided) -> Dict[str, Any]:
    plan = runs.get((host_id, "plan"))
    apply_run = runs.get((host_id, "apply"))
    choice = decided.get(host_id) or {}
    return {
        "host_id": host_id, "hostname": hostname,
        "plan_status": plan.status if plan else None,
        "plan_error": plan.error if plan else None,
        "reclaimable_bytes": plan.reclaimable_bytes if plan else None,
        "cache_bytes": plan.cache_bytes if plan else None,
        "planned": len(plan.packages or []) if plan else 0,
        "approved": choice.get("approved"), "held": choice.get("held") or [],
        "apply_status": apply_run.status if apply_run else None,
        "apply_error": apply_run.error if apply_run else None,
        "removed": len(apply_run.packages or []) if apply_run else 0,
        "cache_status": apply_run.cache_status if apply_run else None,
    }  # fmt: skip


def view(db, rollout) -> Dict[str, Any]:
    """The rollout with every started fleet's hosts: plan, choice, apply."""
    out = rollout.to_dict()
    ids = {h for stage in out["stages"] for h in stage.get("host_ids", [])}
    names = {
        str(h.id): h.fqdn
        for h in db.query(models.Host.id, models.Host.fqdn).filter(
            models.Host.id.in_([uuid.UUID(h) for h in ids] or [uuid.uuid4()])
        )
    }
    for index, stage in enumerate(out["stages"]):
        runs = _runs(db, rollout.id, index) if stage.get("status") != "pending" else {}
        decided = stage.get("decided") or {}
        stage["hosts"] = [_host_row(h, names.get(h), runs, decided)
                          for h in stage.get("host_ids", [])]  # fmt: skip
    return out


# ---------------------------------------------------------------------------
# the fleet report of reclaimable space
# ---------------------------------------------------------------------------


def report_rows(db, host_ids: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """Each host's latest finished plan (any trigger), for the report."""
    runs = models.PackageCleanupRun
    query = db.query(runs).filter(runs.mode == "plan", runs.status == "planned")
    if host_ids is not None:
        if not host_ids:
            return []
        query = query.filter(runs.host_id.in_([uuid.UUID(h) for h in host_ids]))
    latest: Dict[str, models.PackageCleanupRun] = {}
    for run in query.order_by(runs.completed_at):
        latest[str(run.host_id)] = run
    names = {
        str(h.id): h.fqdn
        for h in db.query(models.Host.id, models.Host.fqdn).filter(
            models.Host.id.in_([uuid.UUID(h) for h in latest] or [uuid.uuid4()])
        )
    }
    return [
        {"host_id": host_id, "hostname": names.get(host_id), "status": run.status,
         "packages": run.packages or [], "reclaimable_bytes": run.reclaimable_bytes,
         "cache_bytes": run.cache_bytes, "as_of": _iso(run.completed_at)}
        for host_id, run in latest.items() if host_id in names
    ]  # fmt: skip
