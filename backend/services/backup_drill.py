# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Automated restore drills (ROADMAP 27.2, Enterprise ``backup_ops_engine``
and ``virtualization_engine``).

On its schedule, a host's newest snapshot is cloned into a sandbox VM on the
hypervisor host its drill names -- the clone path (``backup_clone``): a copy
with a name, machine-id and SSH host keys of its own that enrolls as a new
host, the source untouched.  Once it has enrolled (it BOOTED), its agent
runs the drill's probes on itself (``drill_probe``: a service is active, a
port answers, a file's SHA-256 matches); the engine judges them, the verdict
is kept as the host's restore evidence (restore readiness, 27.1), and the VM
and its host record are destroyed whatever the verdict.  A drill that does
not enroll in time fails, and its VM is destroyed too.

The sandbox runs on a network of its own on the hypervisor (IPv4 and IPv6),
fenced by an allow-list (``backup_drill_net``): the copy may reach only the
storage host's restate-proxy, the source's own package sources and the
SysManage server -- never the LAN or the source's live services.  If the
allow-list cannot be made the drill fails; it never runs on an open
network.  Only a network the operator names explicitly overrides this, and
the drill is then shown as not isolated.  The allow-list is removed with
the VM.

Drills are not held by four-eyes: they run on a schedule and build only a
sandbox that is destroyed again.  Setting one up needs Manage Backups and
Create Child Host, and is audited.
"""

import json
import logging
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.services import backup_clone as clones
from backend.services import backup_jobs as jobs
from backend.services import backup_recovery as recovery
from backend.websocket.messages import CommandType

logger = logging.getLogger(__name__)

PROBING = "probing"
PROBE_ACTION = "drill_probe"
PROBE_HOURS = 1


def engine():
    """The backup operations engine when drills can run, else None."""
    ops = module_loader.get_module(clones.OPS_ENGINE)
    if not hasattr(ops, "drill_due") or clones.engines() is None:
        return None
    return ops


def _probes(row: Optional[models.BackupDrillPolicy]) -> List[Dict[str, Any]]:
    try:
        value = json.loads(row.probes) if row is not None and row.probes else []
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def policy_view(row: Optional[models.BackupDrillPolicy]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return {
        "enabled": bool(row.enabled),
        "interval_days": row.interval_days,
        "hypervisor_host_id": (
            str(row.hypervisor_host_id) if row.hypervisor_host_id else None
        ),
        # No network named: the hypervisor's isolated drill network.
        "network": row.network,
        "isolated": not row.network,
        "probes": _probes(row),
        "last_started_at": (
            row.last_started_at.isoformat() if row.last_started_at else None
        ),
    }


def policy_of(db: Session, host_id) -> Optional[models.BackupDrillPolicy]:
    return (
        db.query(models.BackupDrillPolicy)
        .filter(models.BackupDrillPolicy.host_id == host_id)
        .first()
    )


def save_policy(  # pylint: disable=too-many-arguments
    db: Session, eng, host: models.Host, actor: str, *, enabled: bool,
    interval_days: Any, hypervisor_host_id: Optional[str], network: Optional[str],
    probes: Any,
) -> models.BackupDrillPolicy:  # fmt: skip
    """Create or change the host's drill; ValueError(code) when it cannot."""
    clean, why = eng.check_probes(probes)
    if why:
        raise ValueError(why)
    hypervisor = db.get(models.Host, jobs.as_uuid(hypervisor_host_id))
    if hypervisor is None or hypervisor.id not in {
        h.id for h in clones.hypervisors(db)
    }:
        raise ValueError("no_hypervisor")
    row = policy_of(db, host.id)
    if row is None:
        row = models.BackupDrillPolicy(host_id=host.id, created_by=actor)
        db.add(row)
    row.enabled = bool(enabled)
    row.interval_days = eng.drill_interval(interval_days)
    row.hypervisor_host_id = hypervisor.id
    # None (the default) is the isolated drill network; a named one is the
    # operator's explicit choice, and the drill is then not isolated.
    row.network = network or None
    row.probes = json.dumps(clean)
    row.updated_at = jobs.now()
    db.flush()
    return row


def _live_drill(db: Session, host_id) -> bool:
    return (
        db.query(models.BackupRecovery)
        .filter(
            models.BackupRecovery.source_host_id == host_id,
            models.BackupRecovery.kind == recovery.DRILL,
            models.BackupRecovery.state.notin_(recovery.FINAL),
        )
        .first()
        is not None
    )


def hypervisor_busy(db: Session, hypervisor_id) -> bool:
    """A drill already runs on this hypervisor.  Drills there run one at a
    time: each copy may take half its memory (``clone_shape``), so two at
    once could starve it as one copy sized like the original did (lab,
    2026-12-03).  The next drill starts on a later tick."""
    if hypervisor_id is None:
        return False
    return (
        db.query(models.BackupRecovery)
        .filter(
            models.BackupRecovery.target_host_id == hypervisor_id,
            models.BackupRecovery.kind == recovery.DRILL,
            models.BackupRecovery.state.notin_(recovery.FINAL),
        )
        .first()
        is not None
    )


def start(db: Session, eng, row: models.BackupDrillPolicy, now: datetime, actor=None):
    """Clone the host's newest snapshot into a sandbox VM now; a drill that
    cannot start is recorded as a failed drill, with why."""
    host = db.get(models.Host, row.host_id)
    row.last_started_at = now
    if host is None:
        return None
    if _on_key_host(db, host, str(actor or row.created_by)):
        return None  # the tenant's own key (28.5): a drill on its key host
    short = (host.fqdn or "host").split(".")[0]
    body = {"hypervisor_host_id": str(row.hypervisor_host_id),
            "name": eng.drill_name(short, now), "network": row.network,
            "isolated": not row.network,
            "source_action": recovery.LEAVE}  # fmt: skip
    try:
        policy, _t, _s = clones._source(db, host)  # pylint: disable=protected-access
        good = clones._good_snapshots(
            db, policy, host
        )  # pylint: disable=protected-access
        body["snapshot"] = good[0].name if good else ""
        run = clones.perform(
            db, actor or row.created_by, host, body, kind=recovery.DRILL
        )
    except clones.CloneRefused as refused:
        rec = recovery.create(db, recovery.DRILL, host, state=recovery.FAILED,
                              requested_by=actor or row.created_by,
                              snapshot=body.get("snapshot"), name=body["name"])  # fmt: skip
        recovery.fail(rec, f"The drill could not start: {refused.code}")
        rec.result = json.dumps(eng.drill_verdict(False, _probes(row), []))
        return rec
    return recovery.by_run(db, run.id)


def _on_key_host(db: Session, host: models.Host, actor: str) -> bool:
    """A repository on the tenant's own key is drilled on its key host: a
    full restore of the newest snapshot that writes nothing (a sandbox VM
    would need the key inside it).  True when that was asked (or refused,
    logged): either way no VM is built."""
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_key_host as key_host  # noqa: PLC0415
    from backend.services import backup_key_host_ops as ops  # noqa: PLC0415

    policy = (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.host_id == host.id)
        .first()
    )
    if policy is None or not key_host.routes(policy, jobs.CURRENT):
        return False
    try:
        ops.drill(db, policy, actor)
    except key_host.KeyHostRefused as refused:
        logger.warning("Restore drill for host %s could not run on the key host: %s",
                       host.id, refused.code)  # fmt: skip
    return True


def tick(db: Session, now: Optional[datetime] = None) -> None:
    """Start the drills that are due; tear down finished drills' VMs."""
    eng = engine()
    if eng is None:
        return
    now = now or jobs.now()
    for row in db.query(models.BackupDrillPolicy).filter(
        models.BackupDrillPolicy.enabled.is_(True)
    ):
        if _live_drill(db, row.host_id) or hypervisor_busy(db, row.hypervisor_host_id):
            continue
        if eng.drill_due(row.enabled, row.interval_days, row.last_started_at, now):
            try:
                start(db, eng, row, now)
                db.commit()
            except Exception:  # pylint: disable=broad-except
                db.rollback()
                logger.exception(
                    "Restore drill for host %s could not start", row.host_id
                )
    for rec in db.query(models.BackupRecovery).filter(
        models.BackupRecovery.kind == recovery.DRILL,
        models.BackupRecovery.state.notin_(recovery.FINAL),
    ):
        re_resolve(rec)
        db.commit()
    for rec in db.query(models.BackupRecovery).filter(
        models.BackupRecovery.kind == recovery.DRILL,
        models.BackupRecovery.state.in_(recovery.FINAL),
        models.BackupRecovery.child_id.isnot(None),
    ):
        if not recovery.options(rec).get("destroyed"):
            teardown(db, rec)
            db.commit()


# --- probe, judge, destroy -------------------------------------------------------


def probe(db: Session, rec: models.BackupRecovery) -> None:
    """The copy enrolled: its agent runs the drill's probes."""
    policy = db.get(models.BackupPolicy, rec.policy_id)
    row = policy_of(db, rec.source_host_id)
    run = jobs._queue(  # pylint: disable=protected-access
        db, policy, rec.new_host_id, PROBE_ACTION, CommandType.BACKUP_RUN,
        {"policy_id": str(rec.policy_id), "action": PROBE_ACTION, "probes": _probes(row)},
        jobs.SYSTEM_ACTOR,
    )  # fmt: skip
    rec.run_id = run.id
    recovery.move(rec, PROBING)


def _judge(db: Session, rec, found: List[Dict[str, Any]], booted: bool) -> None:
    eng = engine() or module_loader.get_module(clones.OPS_ENGINE)
    row = policy_of(db, rec.source_host_id)
    verdict = eng.drill_verdict(booted, _probes(row), found)
    rec.result = json.dumps(verdict)
    teardown(db, rec)
    if verdict["passed"]:
        recovery.move(rec, recovery.DONE)
    else:
        recovery.fail(rec, "A drill check failed")


def _after_probe(db: Session, rec, run, result: Dict[str, Any]) -> None:
    found = result.get("probes") if run.status == "ok" else None
    _judge(db, rec, found if isinstance(found, list) else [], True)


def _advance(db: Session, rec, now) -> None:
    if recovery.overdue(rec, now, PROBE_HOURS):
        _judge(db, rec, [], True)  # booted, but no probe answered


def _cancel(db: Session, rec) -> None:
    """Canceled while its probes ran: the sandbox goes at once."""
    teardown(db, rec)


recovery.register(
    recovery.Steps(
        states=(PROBING,), advance=_advance, after_run=_after_probe, cancel=_cancel
    )
)


def teardown(db: Session, rec: models.BackupRecovery) -> None:
    """Destroy the sandbox VM and drop its host record; the verdict stays.
    A VM that carries this drill's tag is removed by the tagged teardown
    (backup_clone_teardown: never a VM the drill did not make); one made
    before the tag existed is removed by name, as it always was."""
    # pylint: disable-next=import-outside-toplevel
    from backend.api import child_host_crud

    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_clone_teardown

    if backup_clone_teardown.teardown(db, rec):
        return

    # pylint: disable-next=import-outside-toplevel
    from backend.api.recent_host_deletions import record_recent_child_host_deletion

    child = db.get(models.HostChild, rec.child_id) if rec.child_id else None
    if child is not None:
        if not child_host_crud._try_plan_based_deletion(  # pylint: disable=protected-access
            child, str(child.parent_host_id)
        ):
            logger.error("Drill %s: the VM %s could not be destroyed (no engine)",
                         rec.id, child.child_name)  # fmt: skip
            return
        linked = (
            db.get(models.Host, child.child_host_id) if child.child_host_id else None
        )
        db.delete(child)
        if linked is not None:
            record_recent_child_host_deletion(linked.fqdn, linked.ipv4)
            db.delete(linked)
    _remove_allow_list(rec)
    recovery.set_option(rec, destroyed=True)
    logger.info("Drill %s: the sandbox VM is destroyed", rec.id)


# The plan builders of a drill network, by hypervisor: KVM's (nftables) and
# the BSDs' (pf; bhyve on FreeBSD, vmm on OpenBSD).
_PLANS = {
    "kvm": {"add": "build_drill_firewall_add_plan", "remove": "build_drill_firewall_remove_plan"},
    "bsd": {"add": "build_bsd_drill_firewall_add_plan",
            "remove": "build_bsd_drill_firewall_remove_plan",
            "apply": "build_bsd_drill_network_plan"},
}  # fmt: skip


def drill_plan(virt, kind: str, action: str, drill_id: str, groups=None):
    """The engine's plan for ``action`` on a drill network of a ``kind``
    hypervisor (kvm, bhyve, vmm), or None when the engine has none."""
    family = None
    if kind == "kvm":
        family = "kvm"
    elif kind in ("bhyve", "vmm"):
        family = "bsd"
    name = _PLANS.get(family or "", {}).get(action)
    builder = getattr(virt, name, None) if name else None
    if builder is None:
        return None
    args = ([] if family == "kvm" else [kind]) + [drill_id]
    if action != "remove":
        args.append(groups)
    return builder(*args)


def _dispatch(rec: models.BackupRecovery, action: str, groups=None) -> bool:
    """Send the drill's hypervisor the plan for ``action``; False without one."""
    virt = module_loader.get_module(clones.VIRT_ENGINE)
    kind = recovery.options(rec).get("drill_hypervisor") or "kvm"
    plan = drill_plan(virt, kind, action, uuid.UUID(str(rec.id)).hex, groups)
    if plan is None:
        return False
    # pylint: disable-next=import-outside-toplevel
    from backend.services.proplus_dispatch import enqueue_apply_plan

    enqueue_apply_plan(str(rec.target_host_id), plan, timeout=120)
    return True


def _remove_allow_list(rec: models.BackupRecovery) -> None:
    """The drill's own network and allow-list go with its VM."""
    if not recovery.options(rec).get("drill_network") or rec.target_host_id is None:
        return
    if not _dispatch(rec, "remove"):
        logger.error(
            "Drill %s: its allow-list could not be removed (no engine)", rec.id
        )


def re_resolve(rec: models.BackupRecovery) -> None:
    """Without DNS-filled sets (no dnsmasq nftset; always on pf): the drill's
    names resolved again while it runs, and what is new added (none removed)."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_drill_net as drill_net

    opts = recovery.options(rec)
    if (
        not opts.get("drill_network")
        or opts.get("drill_dns_mode") != drill_net.RERESOLVE
    ):
        return
    applied = opts.get("drill_applied") or []
    more = drill_net.new_addresses(opts.get("drill_dns") or [], applied)
    if not more or not _dispatch(rec, "add", more):
        return
    recovery.set_option(rec, drill_applied=drill_net.merge(applied, more))
    logger.info("Drill %s: added %s to its allow-list (re-resolved)", rec.id, more)


def evidence(db: Session, policy: models.BackupPolicy) -> List[Dict[str, Any]]:
    """The newest passing drill, as restore evidence (good for the drill's
    own interval)."""
    rec = (
        db.query(models.BackupRecovery)
        .filter(
            models.BackupRecovery.kind == recovery.DRILL,
            models.BackupRecovery.source_host_id == policy.host_id,
            models.BackupRecovery.state == recovery.DONE,
        )
        .order_by(models.BackupRecovery.finished_at.desc())
        .first()
    )
    row = policy_of(db, policy.host_id)
    passed = rec.finished_at if rec is not None else None
    # A drill on the tenant's key host (28.5) is the same proof.
    from backend.services import (
        backup_key_host_ops,
    )  # noqa: PLC0415  pylint: disable=import-outside-toplevel

    keyed = backup_key_host_ops.latest_drill(db, policy)
    if (
        keyed is not None
        and keyed.finished_at
        and (passed is None or keyed.finished_at > passed)
    ):
        passed = keyed.finished_at  # fmt: skip
    if passed is None:
        return []
    return [{"kind": "drill", "passed_at": passed,
             "max_age_days": row.interval_days if row is not None else None}]  # fmt: skip
