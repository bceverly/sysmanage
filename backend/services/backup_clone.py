# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Clone a host's snapshot to a virtual machine (ROADMAP 27.2, Enterprise).

One snapshot becomes a NEW host on a hypervisor host the operator picks:

1. ``perform`` -- the STORAGE host gets a ``clone`` run: a restate-proxy grant
   for that one restore of that one snapshot, the VM's size (restate's
   machine description, ``vm_spec``, or an older restate's build sheet)
   and the autoinstall seed (``autoinstall --target vm --image-from``), whose
   installer reads the snapshot through the proxy and restores it as a copy
   with an identity of its own (one copy by its new MAC, ``--as`` its name).
   The seed's first boot writes the copy's own agent settings: this server,
   a new enrollment token and an auto-approve token -- never the source's.
2. ``after_clone`` -- the seed is in: the virtualization engine's plan makes
   the VM on the hypervisor host and boots it on the seed, and the copy is
   tracked as that host's child, approved when it enrolls.

The source host is never touched.  Without the Enterprise engines nothing
can be cloned (402); four-eyes approval holds a clone (kind ``clone``)
whenever the tenant has it on.  Every step is audited.
"""

import inspect
import json
import logging
import re
import secrets
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_key_kinds
from backend.services import backup_proxy as proxy
from backend.services import backup_clone_teardown as teardown
from backend.services import backup_recovery as recovery
from backend.services import backup_seed_network as seed_network
from backend.services import backup_tenant_key as tenant_key

logger = logging.getLogger(__name__)

ACTION = "clone"
KIND = "clone"
CAPTURING = "capturing"
SEEDING = "seeding"
BUILDING = "building"
# A clone's VM installs from the seed and enrolls within this many hours.
BUILD_HOURS = 6
ABILITY = "clone_vm"
OPS_ENGINE = "backup_ops_engine"
VIRT_ENGINE = "virtualization_engine"
GRANT_HOURS = 6
DEFAULT_NETWORK = "default"
_UBUNTU_ISO = "https://releases.ubuntu.com/{v}/ubuntu-{v}-live-server-amd64.iso"


class CloneRefused(Exception):
    """A clone that cannot go: ``code`` (the engine's, or this module's) and
    the HTTP status to answer with."""

    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.status = status


def engines():
    """``(backup_ops_engine, virtualization_engine)`` when both can clone,
    else None."""
    ops = module_loader.get_module(OPS_ENGINE)
    virt = module_loader.get_module(VIRT_ENGINE)
    if not hasattr(ops, "clone_refusal") or not hasattr(virt, "build_kvm_clone_plan"):
        return None
    return ops, virt


def new_mac() -> str:
    """A MAC in QEMU's locally administered range, new for this copy."""
    tail = secrets.token_bytes(3)
    return "52:54:00:" + ":".join(f"{byte:02x}" for byte in tail)


def iso_url(host: models.Host) -> str:
    """The Ubuntu Server ISO of the source's release (the seed is installed
    by that release's installer)."""
    release = (host.platform_release or "").split()[-1:] or [""]
    return _UBUNTU_ISO.format(v=release[0])


def _json_list(text: Optional[str]) -> List[Any]:
    try:
        value = json.loads(text) if text else []
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def hypervisors(db: Session) -> List[models.Host]:
    """Hosts that can take a KVM guest now: active, approved, a privileged
    agent, and KVM among what they reported."""
    found = []
    for host in db.query(models.Host).filter(models.Host.active.is_(True)).all():
        if (
            getattr(host, "approval_status", "approved") == "approved"
            and host.is_agent_privileged
            and "kvm" in _json_list(getattr(host, "virtualization_types", None))
        ):
            found.append(host)
    return sorted(found, key=lambda h: h.fqdn or "")


def _good_snapshots(
    db: Session, policy: models.BackupPolicy, host
) -> List[models.BackupSnapshot]:
    rows = (
        db.query(models.BackupSnapshot)
        .filter(
            models.BackupSnapshot.policy_id == policy.id,
            models.BackupSnapshot.gone_at.is_(None),
        )
        .order_by(models.BackupSnapshot.name.desc())
        .all()
    )
    return [
        row for row in rows
        if jobs.snapshot_repository(row, policy, host) == jobs.CURRENT
    ]  # fmt: skip


def post_quantum_since(db: Session, policy: models.BackupPolicy):
    """When the policy's first post-quantum key was made, or None: every
    snapshot from then on is sealed to one, and the installer a clone boots
    reads OpenPGP keys only (restate's autoinstall), so it cannot be
    cloned.  A post-quantum key's id is 16 hex digits, an OpenPGP
    fingerprint 40."""
    rows = (
        db.query(models.BackupPolicyKey.fingerprint, models.BackupPolicyKey.created_at)
        .filter(models.BackupPolicyKey.policy_id == policy.id)
        .all()
    )
    times = [made for print_, made in rows if made and len(print_ or "") == 16]
    kind = backup_key_kinds.key_kind(getattr(policy, "encrypt_public_key", None))
    if not times and kind == backup_key_kinds.POST_QUANTUM:
        times = [t for t in (policy.encrypt_rotated_at or policy.encrypted_at,) if t]
    return min(times) if times else None


def cloneable(rows: List[models.BackupSnapshot], since) -> List[models.BackupSnapshot]:
    """The snapshots sealed before ``since`` (all of them when None).  With
    no capture time, the time the server first saw it: never earlier than
    the capture, so a snapshot seen before ``since`` was sealed before it."""
    if since is None:
        return rows
    return [row for row in rows if (row.created_at or row.seen_at) is not None
            and (row.created_at or row.seen_at) < since]  # fmt: skip


def _refuse_post_quantum(db, policy, host, snapshot: Optional[str]) -> None:
    """CloneRefused("post_quantum") when the snapshot asked for (or, with
    none asked for, every snapshot) is sealed to a post-quantum key."""
    good = _good_snapshots(db, policy, host)
    since = post_quantum_since(db, policy)
    names = {row.name for row in cloneable(good, since)}
    if snapshot:
        if snapshot not in names and snapshot in {row.name for row in good}:
            raise CloneRefused("post_quantum")
    elif good and not names:
        raise CloneRefused("post_quantum")


def _is_ubuntu(host: models.Host) -> bool:
    text = f"{host.platform or ''} {host.platform_release or ''}".lower()
    return "ubuntu" in text


def _is_x86_64(host: models.Host) -> bool:
    arch = (getattr(host, "machine_architecture", None) or "").lower()
    return arch in ("", "x86_64", "amd64")


def _name_free(db: Session, hypervisor: Optional[models.Host], name: str) -> bool:
    # The copy enrolls as NAME, or NAME.<its domain>: neither may be taken.
    taken = db.query(models.Host).filter(
        (models.Host.fqdn == name)
        | models.Host.fqdn.startswith(f"{name}.", autoescape=True)
    )
    if taken.first() is not None:
        return False
    if hypervisor is None:
        return True
    return (
        db.query(models.HostChild)
        .filter(
            models.HostChild.parent_host_id == hypervisor.id,
            models.HostChild.child_name == name,
        )
        .first()
        is None
    )


def facts(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session, host, policy, target, snapshot: Optional[str],
    hypervisor: Optional[models.Host], name: Optional[str],
) -> Dict[str, Any]:  # fmt: skip
    """What ``clone_refusal`` decides on, as plain data."""
    snapshots = {row.name for row in _good_snapshots(db, policy, host)}
    ready = [h.id for h in hypervisors(db)]
    return {
        "ubuntu": _is_ubuntu(host),
        "x86_64": _is_x86_64(host),
        "escrow_keyed": jobs.escrow_keyed(policy),
        "proxy": proxy.uses_proxy(target),
        "storage_ready": ABILITY in jobs.storage_abilities(policy),
        "snapshot": snapshot in snapshots if snapshot else bool(snapshots),
        "hypervisor": hypervisor is None or hypervisor.id in ready,
        "name_free": not name or _name_free(db, hypervisor, name),
    }


def _source(db: Session, host: models.Host):
    """``(policy, target, storage host)`` of the host's backups, or refused."""
    policy = (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.host_id == host.id)
        .first()
    )
    target = jobs.target_of(db, policy) if policy is not None else None
    storage = jobs.storage_host(db, target) if target is not None else None
    if policy is None or target is None or storage is None:
        raise CloneRefused("not_backed_up")
    if policy.storage_acked_version < 1:
        raise CloneRefused("storage_not_ready")
    return policy, target, storage


def options(db: Session, host: models.Host) -> Dict[str, Any]:
    """What the dialog offers: the snapshots, the hypervisor hosts, the
    defaults -- and, when no clone can be made at all, why."""
    eng = engines()
    if eng is None:
        raise CloneRefused("not_licensed", 402)
    try:
        policy, target, _storage = _source(db, host)
        _refuse_post_quantum(db, policy, host, None)
    except CloneRefused as refused:
        return {"available": False, "refusal": refused.code}
    refusal = tenant_key.refusal_code(
        eng[0].clone_refusal(facts(db, host, policy, target, None, None, None)), policy
    )
    short = re.sub(r"[^a-z0-9-]+", "-", (host.fqdn or "").split(".")[0].lower())
    short = short.strip("-")[:50] or "host"
    return {
        "available": refusal is None,
        "refusal": refusal,
        "snapshots": [row.name for row in cloneable(
            _good_snapshots(db, policy, host), post_quantum_since(db, policy))][:100],
        "hypervisors": [{"id": str(h.id), "fqdn": h.fqdn} for h in hypervisors(db)],
        "defaults": {"name": f"{short}-clone", "network": DEFAULT_NETWORK,
                     "iso_url": iso_url(host)},  # fmt: skip
    }


def check(db: Session, host: models.Host, body: Dict[str, Any]):
    """The request, refused if it cannot go: ``(policy, target, storage,
    hypervisor)``."""
    eng = engines()
    if eng is None:
        raise CloneRefused("not_licensed", 402)
    policy, target, storage = _source(db, host)
    _refuse_post_quantum(db, policy, host, body.get("snapshot"))
    hypervisor = db.get(models.Host, jobs.as_uuid(body.get("hypervisor_host_id")))
    if hypervisor is None:
        raise CloneRefused("no_hypervisor")
    refusal = eng[0].clone_refusal(
        facts(
            db, host, policy, target, body.get("snapshot"), hypervisor, body.get("name")
        )
    )
    if refusal:
        raise CloneRefused(tenant_key.refusal_code(refusal, policy))
    return policy, target, storage, hypervisor


def refuse_unsigned(db: Session, host: models.Host, body: Dict[str, Any]) -> None:
    """CloneRefused("unsigned") when the snapshot asked for is not signed and
    the operator did not acknowledge it (``acknowledge_unsigned``), as a
    restore or a restore onto another host asks.  A migration's fresh
    capture is not chosen yet, so it has nothing to acknowledge."""
    if body.get("fresh_capture") or body.get("acknowledge_unsigned"):
        return
    policy, _target, _storage = _source(db, host)
    name = body.get("snapshot")
    for row in _good_snapshots(db, policy, host):
        if row.name == name and not row.signed:
            raise CloneRefused("unsigned")


def _enrollment_token(hypervisor: models.Host) -> Optional[str]:
    """A one-use token placing the copy in the hypervisor's tenant (a child
    host's placement); None where there are no tenants."""
    # pylint: disable-next=import-outside-toplevel
    from backend.api.child_host_creation_dispatch import _child_enrollment_token

    return _child_enrollment_token(hypervisor.id)


def perform(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session, actor: str, host: models.Host, body: Dict[str, Any],
    approved_by: Optional[str] = None, kind: str = recovery.CLONE,
) -> models.BackupRun:  # fmt: skip
    """Queue the storage host's half of the clone (checked again: things may
    have changed while a request waited for its approver), and record it as
    a recovery of ``kind`` (a clone, a migration's clone or a drill)."""
    policy, target, storage, hypervisor = check(db, host, body)
    run = _queue_clone(db, actor, host, body, approved_by,
                       (policy, target, storage, hypervisor))  # fmt: skip
    recovery.create(
        db, kind, host, state=SEEDING, requested_by=actor, policy_id=policy.id,
        target_host_id=hypervisor.id, snapshot=body["snapshot"], name=body["name"],
        run_id=run.id, approved_by=approved_by,
        source_action=body.get("source_action") or recovery.LEAVE,
        options={"network": body.get("network") or DEFAULT_NETWORK,
                 "wipe_source_id": body.get("wipe_source_id"),
                 "keep_network": keep_network(body)},
    )  # fmt: skip
    return run


def keep_network(body: Dict[str, Any]) -> bool:
    """A copy on another machine keeps the network its installer gave it
    unless the operator chose the snapshot's (``keep_network: false``)."""
    value = body.get("keep_network")
    return value if isinstance(value, bool) else True


def migrate(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session, actor: str, host: models.Host, body: Dict[str, Any],
    approved_by: Optional[str] = None,
) -> models.BackupRecovery:  # fmt: skip
    """A live host to a virtual machine: a fresh capture first (asked for
    as "Back up now" is, within the target's concurrency), then the clone
    of that snapshot."""
    policy, _target, _storage, hypervisor = check(db, host, body)
    key = getattr(policy, "encrypt_public_key", None)
    if backup_key_kinds.key_kind(key) == backup_key_kinds.POST_QUANTUM:
        # The fresh capture would be sealed to the post-quantum key.
        raise CloneRefused("post_quantum")
    policy.capture_requested_at = policy.capture_requested_at or jobs.now()
    kept = {k: v for k, v in body.items() if k != "snapshot"}
    return recovery.create(
        db, recovery.MIGRATE, host, state=CAPTURING, requested_by=actor,
        policy_id=policy.id, target_host_id=hypervisor.id, name=body["name"],
        approved_by=approved_by,
        source_action=body.get("source_action") or recovery.LEAVE,
        options={"network": body.get("network") or DEFAULT_NETWORK,
                 "wipe_source_id": body.get("wipe_source_id"), "clone": kept,
                 "keep_network": keep_network(body)},
    )  # fmt: skip


def _captured(db: Session, rec) -> None:
    """The migration's fresh capture: clone it once it is in."""
    run = (
        db.query(models.BackupRun)
        .filter(models.BackupRun.policy_id == rec.policy_id,
                models.BackupRun.action == "capture",
                models.BackupRun.queued_at >= rec.created_at)
        .order_by(models.BackupRun.queued_at.desc())
        .first()
    )  # fmt: skip
    if run is None or run.status in jobs.PENDING:
        return
    host = db.get(models.Host, rec.source_host_id)
    if run.status not in jobs.GOOD_CAPTURE or not run.snapshot or host is None:
        recovery.fail(rec, run.message or f"The fresh capture ended {run.status}")
        return
    body = dict(recovery.options(rec).get("clone") or {}, snapshot=run.snapshot)
    try:
        queued = _queue_clone(db, rec.requested_by, host, body, rec.approved_by,
                              check(db, host, body))  # fmt: skip
    except CloneRefused as refused:
        recovery.fail(rec, f"The clone could not start: {refused.code}")
        return
    rec.run_id, rec.snapshot = queued.id, run.snapshot
    recovery.move(rec, SEEDING)


def _queue_clone(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session, actor: str, host: models.Host, body: Dict[str, Any],
    approved_by: Optional[str], checked,
) -> models.BackupRun:  # fmt: skip
    policy, target, storage, hypervisor = checked
    run_id = str(uuid.uuid4())
    client = f"clone-{run_id}"
    enroll = {"auto_approve_token": str(uuid.uuid4())}
    token = _enrollment_token(hypervisor)
    if token:
        enroll["enrollment_token"] = token
    params = {
        "run_id": run_id,
        "policy_id": str(policy.id),
        "action": ACTION,
        "snapshot": body["snapshot"],
        "name": body["name"],
        "mac": new_mac(),
        "proxy": {
            "url": f"{proxy.base_url(target)}/v1/{client}",
            **proxy.trust(target),
        },
        "enroll": enroll,
        "hours": GRANT_HOURS,
        "needs_key": jobs.encrypted(policy),
        # restate 6.0.0.1+ (vm_spec) is given these as job keys, so the VM it
        # describes is the one asked for; SysManage's caps still apply after.
        "vm": vm_choices(body),
    }
    record = {
        "source_host_id": str(host.id),
        "hypervisor_host_id": str(hypervisor.id),
        "memory_mib": body.get("memory_mib"),
        "vcpus": body.get("vcpus"),
        "network": body.get("network") or DEFAULT_NETWORK,
        "iso_url": body.get("iso_url") or iso_url(host),
        "approved_by": approved_by,
        # A drill's sandbox on the hypervisor's isolated drill network.
        "isolated": bool(body.get("isolated")),
        # Whose network settings the installer's restore keeps (the seed's).
        "keep_network": keep_network(body),
    }
    run = jobs._queue(  # pylint: disable=protected-access
        db, policy, storage.id, ACTION, jobs.CommandType.BACKUP_RUN, params, actor,
        record=record,
    )  # fmt: skip
    logger.info(
        "Clone of host %s (snapshot %s) to %s on %s queued as run %s",
        host.id, body["snapshot"], body["name"], hypervisor.fqdn, run.id,
    )  # fmt: skip
    return run


def vm_choices(body: Dict[str, Any]) -> Dict[str, Any]:
    """The operator's network, memory and vCPUs, as the storage host's
    restate is told them.  A drill's network is its own sandbox, made only
    once the seed is in, so restate is not told one for a drill."""
    out: Dict[str, Any] = {}
    if body.get("network") and not body.get("isolated"):
        out["network"] = body["network"]
    if body.get("memory_mib"):
        out["memory_mib"] = body["memory_mib"]
    if body.get("vcpus"):
        out["cpus"] = body["vcpus"]
    return out


def _params(run: models.BackupRun) -> Dict[str, Any]:
    try:
        value = json.loads(run.parameters) if run.parameters else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _strip_seed(run: models.BackupRun, result: Dict[str, Any]) -> None:
    """The seed holds the grant's token and the copy's enrollment token: it
    goes into the hypervisor's plan, never into the run history."""
    kept = dict(result)
    if isinstance(kept.get("clone"), dict):
        kept["clone"] = {k: v for k, v in kept["clone"].items() if k != "seed"}
    run.result = json.dumps(kept)
    params = _params(run)
    params.pop("enroll", None)
    run.parameters = json.dumps(params)


def _child(params, hypervisor, source) -> models.HostChild:
    now = jobs.now()
    return models.HostChild(
        parent_host_id=hypervisor.id,
        child_name=params["name"],
        child_type="kvm",
        hostname=params["name"],
        status="creating",
        installation_step=_("Installing from the snapshot of %s") % source.fqdn,
        distribution="Ubuntu",
        distribution_version=(source.platform_release or "")[:50] or None,
        auto_approve_token=(params.get("enroll") or {}).get("auto_approve_token"),
        created_at=now,
        updated_at=now,
    )


def _drill_network(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session, virt, run, rec, result: Dict[str, Any], source
) -> Optional[Dict[str, Any]]:
    """A drill's sandbox: its own network and its allow-list (storage proxy,
    the source's package sources, SysManage server), or None -- the drill
    failed, never put on an open network."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_drill_net as drill_net

    why = None
    if not hasattr(virt, "drill_plan_parts"):
        why = ("The virtualization engine cannot fence a drill's network; update it, "
               "or name a network for the drill")  # fmt: skip
    else:
        policy = db.get(models.BackupPolicy, rec.policy_id)
        try:
            server = (result.get("clone") or {}).get("server_url")
            allow, dns, report = drill_net.allow_list(
                drill_net.wanted(db, source, policy, server)
            )
        except drill_net.DrillNetRefused as refused:
            why = str(refused)
        else:
            drill_id = uuid.UUID(str(rec.id)).hex
            mode = drill_net.dns_mode(db.get(models.Host, rec.target_host_id))
            drill_net.record(run, allow, dns, mode, report)
            recovery.set_option(rec, drill_network=True, drill_dns=dns, drill_applied=allow,
                                drill_dns_mode=mode, drill_hypervisor="kvm")  # fmt: skip
            return {"isolated": True, "drill_id": drill_id, "allow": allow, "dns": dns,
                    "dns_sets": mode == drill_net.NFTSET,
                    "network": virt.drill_network_name(drill_id)}  # fmt: skip
    recovery.fail(rec, why)
    logger.error("Drill clone run %s: %s", run.id, why)
    return None


def _is_metal(clone: Dict[str, Any], params: Dict[str, Any]) -> bool:
    """A rebuild over PXE rather than a VM."""
    return clone.get("target") == "metal" or params.get("target") == "metal"


def _rebuild_on_metal(db: Session, run, rec, result: Dict[str, Any], seed) -> None:
    """A rebuild over PXE: the provisioning engine serves the seed."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_pxe

    _strip_seed(run, result)
    backup_pxe.after_seed(db, run, rec, seed)


def _no_vm_to_make(run, rec) -> None:
    logger.error(
        "Clone run %s ended %s without a VM to make (%s)",
        run.id,
        run.status,
        run.message,
    )
    if rec is not None:
        recovery.fail(rec, run.message or f"The clone ended {run.status} "
                                          "without a virtual machine to make")  # fmt: skip


def _network_and_extra(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session, virt, run, rec, params: Dict[str, Any], result: Dict[str, Any], source
) -> Optional[Tuple[str, Dict[str, Any]]]:
    """The network the VM goes on and the plan's extra fields; None when a
    drill's sandbox could not be made (the drill has failed)."""
    if not params.get("isolated"):
        return params.get("network") or DEFAULT_NETWORK, {}
    extra = _drill_network(db, virt, run, rec, result, source)
    if extra is None:
        return None
    return extra.pop("network"), extra


def _send_plan(virt, hypervisor, child, plan, db=None) -> None:
    """Queue the plan on the hypervisor and link its reply to the child, in
    ``db`` when it is the hypervisor's database (committed with it)."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services.proplus_dispatch import (
        enqueue_apply_plan,
        register_child_host_correlation,
    )

    # The install, and one more for an installer that failed early.
    minutes = getattr(virt, "CLONE_INSTALL_MINUTES", 120) + getattr(
        virt, "CLONE_RETRY_MINUTES", 0
    )
    message_id = enqueue_apply_plan(
        str(hypervisor.id), plan, timeout=minutes * 60 + 1800, db=db
    )
    register_child_host_correlation(
        message_id, str(child.id), "create", str(hypervisor.id), db
    )


def _shape(ops, vm, params, hypervisor) -> Optional[Dict[str, Any]]:
    """The copy's VM size, never more than the hypervisor can give one copy:
    an original with as much memory as its hypervisor otherwise gets an
    installer the OOM killer takes (lab, 2026-12-03).  An engine built
    before ``clone_shape`` took the hypervisor sizes it as it always did."""
    try:
        takes = "hypervisor" in inspect.signature(ops.clone_shape).parameters
    except (TypeError, ValueError):
        takes = False
    if not takes or hypervisor is None:
        return ops.clone_shape(vm, params)
    room = {
        "memory_mib": hypervisor.memory_total_mb,
        "cpus": hypervisor.cpu_threads or hypervisor.cpu_cores,
    }
    return ops.clone_shape(vm, params, room)


def _with_network(run, params: Dict[str, Any], seed: Optional[str]) -> Optional[str]:
    """The seed with the operator's network choice in its restore; None (the
    run's message says why) when restate wrote no restore to put it in."""
    if not seed:
        return seed
    try:
        return seed_network.apply(seed, params.get("keep_network"))
    except seed_network.SeedNetworkError:
        run.message = _("The installer seed has no restore step that the network "
                        "choice can be applied to; nothing was installed")  # fmt: skip
        logger.error(
            "Clone run %s: the seed has no %r line", run.id, seed_network.RESTORE
        )
        return None


def _spec_extra(
    virt, run, vm: Optional[Dict[str, Any]], params: Dict[str, Any]
) -> Dict[str, Any]:
    """restate's ``virt_install`` list for the plan, when the storage host's
    restate gave the VM as data (``vm_spec``) and the engine builds from it;
    logged either way, so the run says which way its VM was sized."""
    if not vm or vm.get("spec") != "vm_spec":
        logger.info(
            "Clone run %s: the VM is sized from restate's build sheet line", run.id
        )
        return {}
    first = (vm.get("networks") or [{}])[0] or {}
    if first.get("mac") and first.get("mac") != params.get("mac"):
        # The seed finds the copy by the copies file's MAC, which the plan
        # gives the VM: restate's own word for it is only reported.
        logger.warning("Clone run %s: restate's VM has MAC %s, not the copy's %s",
                       run.id, first.get("mac"), params.get("mac"))  # fmt: skip
    fields = getattr(getattr(virt, "KvmCloneRequest", None), "model_fields", {}) or {}
    if "virt_install" not in fields or not vm.get("virt_install"):
        logger.info("Clone run %s: restate gave the VM as data; this virtualization "
                    "engine sizes it from the numbers alone", run.id)  # fmt: skip
        return {}
    logger.info("Clone run %s: the VM is built from restate's vm_spec virt_install list",
                run.id)  # fmt: skip
    return {"virt_install": list(vm["virt_install"])}


def _building(rec, child, extra: Dict[str, Any], shape: Dict[str, Any]) -> None:
    """The recovery (if any) owns the child being made and is building."""
    if rec is None:
        return
    rec.child_id = child.id
    if extra.get("owner"):
        recovery.set_option(rec, vm_owner=extra["owner"],
                            vm_disks=len(shape.get("disks_gib") or [1]))  # fmt: skip
    recovery.move(rec, BUILDING)


def after_clone(
    db: Session, run: models.BackupRun, _policy, result: Dict[str, Any]
) -> None:
    """The storage host's half ended: on a seed, make the VM (the
    hypervisor's plan) and track the copy as that host's child."""
    params = _params(run)
    clone = result.get("clone") or {}
    seed = _with_network(run, params, clone.get("seed") if run.status == "ok" else None)
    vm = clone.get("vm")
    rec = recovery.by_run(db, run.id)
    if rec is not None and rec.state in recovery.FINAL:
        # Canceled (or failed) while the seed was written: nothing is made.
        _strip_seed(run, result)
        logger.info("Clone run %s: recovery %s ended %s; no VM is made",
                    run.id, rec.id, rec.state)  # fmt: skip
        return
    if _is_metal(clone, params):
        _rebuild_on_metal(db, run, rec, result, seed)
        return
    eng = engines()
    hypervisor = db.get(models.Host, jobs.as_uuid(params.get("hypervisor_host_id")))
    source = db.get(models.Host, jobs.as_uuid(params.get("source_host_id")))
    shape = _shape(eng[0], vm, params, hypervisor) if eng and vm else None
    _strip_seed(run, result)
    if not seed or shape is None or hypervisor is None or source is None:
        _no_vm_to_make(run, rec)
        return
    virt = eng[1]
    where = _network_and_extra(db, virt, run, rec, params, result, source)
    if where is None:
        return
    network, extra = where
    if rec is not None and teardown.engine_tags(virt):
        # The VM carries its recovery's tag: only it is ever torn down.
        extra["owner"] = teardown.owner_of(rec)
    extra.update(_spec_extra(virt, run, vm, params))
    plan = virt.build_kvm_clone_plan(virt.KvmCloneRequest(
        vm_name=params["name"], seed=seed, iso_url=params.get("iso_url"), mac=params["mac"],
        network=network, **shape, **extra,
    ))  # fmt: skip
    child = _child(params, hypervisor, source)
    db.add(child)
    db.flush()
    _building(rec, child, extra, shape)
    _send_plan(virt, hypervisor, child, plan, db)
    run.message = (_("Seed written; %(name)s is being installed on %(hypervisor)s")
                   % {"name": params["name"], "hypervisor": hypervisor.fqdn})[:500]  # fmt: skip
    logger.info(
        "Clone run %s: VM %s is being made on %s",
        run.id,
        params["name"],
        hypervisor.fqdn,
    )


# --- the copy enrolls ---------------------------------------------------------


def _advance(db: Session, rec, now) -> None:
    """Building: the copy has enrolled once its child host links to a host.
    A drill then probes it; anything else goes on to the source."""
    if rec.state in (CAPTURING, SEEDING):
        if rec.state == CAPTURING:
            _captured(db, rec)
        if rec.state in (CAPTURING, SEEDING) and recovery.overdue(rec, now):
            recovery.fail(rec, "The storage host did not answer the clone")
        return
    child = db.get(models.HostChild, rec.child_id) if rec.child_id else None
    if child is None:
        recovery.fail(rec, "The virtual machine's record is gone")
        return
    if child.status in ("error", "failed"):
        _fail_building(db, rec, getattr(child, "error_message", None)
                       or "The virtual machine could not be made")  # fmt: skip
        return
    _child_step(db, child, now)
    if child.child_host_id:
        rec.new_host_id = child.child_host_id
        if rec.kind == recovery.DRILL:
            # pylint: disable-next=import-outside-toplevel
            from backend.services import backup_drill

            backup_drill.probe(db, rec)
            return
        recovery.new_host_up(db, rec)
        return
    if _hypervisor_silent(db, rec, now):
        _fail_building(
            db, rec, "The hypervisor stopped answering while the copy was being made"
        )
        return
    if recovery.overdue(rec, now, BUILD_HOURS):
        _fail_building(db, rec, "The new host did not enroll in time")


def _fail_building(db: Session, rec, message: str) -> None:
    """A copy that failed while it was being made: what its plan made goes
    (canceled the same way, ``_cancel``)."""
    recovery.fail(rec, message)
    teardown.after_stop(db, rec)


def _cancel(db: Session, rec) -> None:
    """Canceled once its VM was being made: the VM, its disks and seed (and
    a drill's sandbox network) go at once, not at the next drill tick."""
    if rec.state == BUILDING:
        teardown.after_stop(db, rec)


def _child_step(db: Session, child: models.HostChild, now) -> None:
    """The child host's step moves on from "Installing from the snapshot"
    once the copy is up: its VM started (the plan finished), then it
    enrolled -- and a child still marked creating then is running."""
    if child.child_host_id:
        host = db.get(models.Host, child.child_host_id)
        name = (host.fqdn if host is not None else None) or child.child_name
        step = _("Enrolled as a new host: %s") % name
        if child.status == "creating":
            child.status = "running"
    elif child.status == "running":
        step = _("Installed and started; waiting for the new host to enroll")
    else:
        return
    if child.installation_step != step[:100]:
        child.installation_step = step[:100]
        child.installation_step_number = None
        child.installation_total_steps = None
        child.installation_step_at = now
        child.updated_at = now


# A hypervisor whose agent has not reported for this long while a copy is
# being made on it has stopped (autoupd-lab kernel-panicked mid-install and the
# drill sat in "building" for hours, 2026-12-03): fail now, not at BUILD_HOURS.
HYPERVISOR_SILENT_MINUTES = 30


def _hypervisor_silent(db: Session, rec, now) -> bool:
    if rec.target_host_id is None:
        return False
    hypervisor = db.get(models.Host, rec.target_host_id)
    heard = getattr(hypervisor, "last_access", None) if hypervisor else None
    if heard is None:
        return False
    if getattr(heard, "tzinfo", None) is not None:
        heard = heard.replace(tzinfo=None)
    quiet = timedelta(minutes=HYPERVISOR_SILENT_MINUTES)
    return now - heard > quiet and recovery.overdue(
        rec, now, quiet.total_seconds() / 3600
    )


recovery.register(
    recovery.Steps(
        states=(CAPTURING, SEEDING, BUILDING), advance=_advance, cancel=_cancel
    )
)
