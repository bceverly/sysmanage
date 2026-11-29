# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Clone a host's snapshot to a virtual machine (ROADMAP 27.2, Enterprise).

One snapshot becomes a NEW host on a hypervisor host the operator picks:

1. ``perform`` -- the STORAGE host gets a ``clone`` run: a restate-proxy grant
   for that one restore of that one snapshot, the build sheet (the VM's size)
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

import json
import logging
import re
import secrets
import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_proxy as proxy

logger = logging.getLogger(__name__)

ACTION = "clone"
KIND = "clone"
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


def _is_ubuntu(host: models.Host) -> bool:
    text = f"{host.platform or ''} {host.platform_release or ''}".lower()
    return "ubuntu" in text


def _is_x86_64(host: models.Host) -> bool:
    arch = (getattr(host, "machine_architecture", None) or "").lower()
    return arch in ("", "x86_64", "amd64")


def _name_free(db: Session, hypervisor: Optional[models.Host], name: str) -> bool:
    # The copy enrolls as NAME, or NAME.<its domain>: neither may be taken.
    taken = db.query(models.Host).filter(
        (models.Host.fqdn == name) | models.Host.fqdn.like(f"{name}.%")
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
    except CloneRefused as refused:
        return {"available": False, "refusal": refused.code}
    refusal = eng[0].clone_refusal(facts(db, host, policy, target, None, None, None))
    short = re.sub(r"[^a-z0-9-]+", "-", (host.fqdn or "").split(".")[0].lower())
    short = short.strip("-")[:50] or "host"
    return {
        "available": refusal is None,
        "refusal": refusal,
        "snapshots": [row.name for row in _good_snapshots(db, policy, host)][:100],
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
    hypervisor = db.get(models.Host, jobs.as_uuid(body.get("hypervisor_host_id")))
    if hypervisor is None:
        raise CloneRefused("no_hypervisor")
    refusal = eng[0].clone_refusal(
        facts(
            db, host, policy, target, body.get("snapshot"), hypervisor, body.get("name")
        )
    )
    if refusal:
        raise CloneRefused(refusal)
    return policy, target, storage, hypervisor


def _enrollment_token(hypervisor: models.Host) -> Optional[str]:
    """A one-use token placing the copy in the hypervisor's tenant (a child
    host's placement); None where there are no tenants."""
    # pylint: disable-next=import-outside-toplevel
    from backend.api.child_host_creation_dispatch import _child_enrollment_token

    return _child_enrollment_token(hypervisor.id)


def perform(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session, actor: str, host: models.Host, body: Dict[str, Any],
    approved_by: Optional[str] = None,
) -> models.BackupRun:  # fmt: skip
    """Queue the storage host's half of the clone (checked again: things may
    have changed while a request waited for its approver)."""
    policy, target, storage, hypervisor = check(db, host, body)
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
    }
    record = {
        "source_host_id": str(host.id),
        "hypervisor_host_id": str(hypervisor.id),
        "memory_mib": body.get("memory_mib"),
        "vcpus": body.get("vcpus"),
        "network": body.get("network") or DEFAULT_NETWORK,
        "iso_url": body.get("iso_url") or iso_url(host),
        "approved_by": approved_by,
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


def _child(run, params, hypervisor, source) -> models.HostChild:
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


def after_clone(
    db: Session, run: models.BackupRun, _policy, result: Dict[str, Any]
) -> None:
    """The storage host's half ended: on a seed, make the VM (the
    hypervisor's plan) and track the copy as that host's child."""
    params = _params(run)
    seed = (result.get("clone") or {}).get("seed") if run.status == "ok" else None
    vm = (result.get("clone") or {}).get("vm")
    eng = engines()
    hypervisor = db.get(models.Host, jobs.as_uuid(params.get("hypervisor_host_id")))
    source = db.get(models.Host, jobs.as_uuid(params.get("source_host_id")))
    shape = eng[0].clone_shape(vm, params) if eng and vm else None
    _strip_seed(run, result)
    if not seed or shape is None or hypervisor is None or source is None:
        logger.error(
            "Clone run %s ended %s without a VM to make (%s)",
            run.id,
            run.status,
            run.message,
        )
        return
    virt = eng[1]
    plan = virt.build_kvm_clone_plan(virt.KvmCloneRequest(
        vm_name=params["name"], seed=seed, iso_url=params.get("iso_url"), mac=params["mac"],
        network=params.get("network") or DEFAULT_NETWORK, **shape,
    ))  # fmt: skip
    child = _child(run, params, hypervisor, source)
    db.add(child)
    db.flush()
    # pylint: disable-next=import-outside-toplevel
    from backend.services.proplus_dispatch import (
        enqueue_apply_plan,
        register_child_host_correlation,
    )

    minutes = getattr(virt, "CLONE_INSTALL_MINUTES", 120)
    message_id = enqueue_apply_plan(
        str(hypervisor.id), plan, timeout=minutes * 60 + 1800
    )
    register_child_host_correlation(
        message_id, str(child.id), "create", str(hypervisor.id)
    )
    run.message = (_("Seed written; %(name)s is being installed on %(hypervisor)s")
                   % {"name": params["name"], "hypervisor": hypervisor.fqdn})[:500]  # fmt: skip
    logger.info(
        "Clone run %s: VM %s is being made on %s",
        run.id,
        params["name"],
        hypervisor.fqdn,
    )
