# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Recovery over PXE (ROADMAP 27.2, Enterprise ``backup_ops_engine`` and
``provisioning_engine``).

**Rebuild a host on new or repaired hardware.**  The storage host's restate
writes an autoinstall seed for ``--target metal`` whose installer reads the
host's snapshot through restate-proxy (a ``clone`` run with ``target:
metal``); the provisioning engine serves that seed to ONE machine, by its
MAC (an install assignment whose finish template is the seed).  The operator
then boots that machine from the network.

* ``identity: keep`` -- a dead host rebuilt as itself: the snapshot is
  restored with its own identity, and the first boot takes over the host's
  own record with a one-time re-enroll code.  Refused while the host still
  reports in (two live machines would answer as one).
* ``identity: new`` -- a migration to new hardware: a copy with a name of its
  own enrolls as a new host; then the source is dealt with as asked.

The assignment is disarmed as soon as the machine has started the installer
(its answer file is still served by its token), so a machine that boots from
the network first does not reinstall itself at the installer's reboot; the
seed's template, which holds the grant's token and the re-enroll code, is
deleted when the recovery ends.

**Wipe the old host and enroll it again** (``wipe``, the source's step): an
install assignment for its wired NIC with an install source the operator
picked, then the agent's own reboot.  A machine that comes back from its own
disk instead was not set to boot from the network: the assignment is
removed at once, so it can never wipe the host later by surprise.
"""

import logging
import re
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.security import agent_reenroll
from backend.services import backup_clone as clones
from backend.services import backup_jobs as jobs
from backend.services import backup_proxy as proxy
from backend.services import backup_recovery as recovery
from backend.services import backup_tenant_key as tenant_key
from backend.services import backup_transfer as transfer
from backend.services import config_mgmt_dispatch

logger = logging.getLogger(__name__)

OPS_ENGINE = "backup_ops_engine"
PROV_ENGINE = "provisioning_engine"
WAITING_BOOT = "waiting_boot"
INSTALLING = "installing"
# The grant and the re-enroll code last a day: the machine must boot by then.
GRANT_HOURS = 24
INSTALL_HOURS = 30
WIPE_HOURS = 2


class PxeRefused(Exception):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.status = status


def engines():
    """``(backup_ops_engine, provisioning_engine)`` when both can, else None."""
    ops = module_loader.get_module(OPS_ENGINE)
    prov = module_loader.get_module(PROV_ENGINE)
    if not hasattr(ops, "rebuild_refusal") or not hasattr(
        prov, "InstallCatalogService"
    ):
        return None
    return ops, prov


# --- what there is to boot ---------------------------------------------------


def install_sources(db: Session, ubuntu_only: bool) -> List[models.InstallSource]:
    rows = (
        db.query(models.InstallSource)
        .filter(models.InstallSource.enabled.is_(True))
        .order_by(models.InstallSource.name)
        .all()
    )
    rows = [r for r in rows if (r.purpose or "install") == "install"]
    if ubuntu_only:
        rows = [r for r in rows if (r.os_family or "").lower() == "ubuntu"
                and r.template_type == "autoinstall"
                and (r.arch or "x86_64") in ("x86_64", "amd64")]  # fmt: skip
    return rows


def _disk_bytes(machine: models.DiscoveredHost) -> Optional[int]:
    facts = machine.facts if isinstance(machine.facts, dict) else {}
    sizes = [
        d.get("size_bytes") for d in facts.get("disks") or [] if isinstance(d, dict)
    ]
    total = sum(s for s in sizes if isinstance(s, int) and s > 0)
    return total or None


def machines(db: Session) -> List[Dict[str, Any]]:
    """Machines waiting in the discovery list, beside the source's sheet."""
    rows = (
        db.query(models.DiscoveredHost)
        .filter(models.DiscoveredHost.state == "discovered")
        .order_by(models.DiscoveredHost.last_seen_at.desc())
        .limit(200)
        .all()
    )
    return [{"mac": m.mac_address, "hostname": m.hostname, "cpus": m.cpu_count,
             "memory_mib": m.memory_mb, "disk_bytes": _disk_bytes(m),
             "product": m.product_name, "serial": m.serial_number}
            for m in rows]  # fmt: skip


def wired_mac(db: Session, host: models.Host) -> Optional[str]:
    """The MAC of the host's first wired NIC that is up with an IPv4
    address -- the one a PXE boot would use."""
    nics = (
        db.query(models.NetworkInterface)
        .filter(models.NetworkInterface.host_id == host.id)
        .order_by(models.NetworkInterface.interface_name)
        .all()
    )
    for nic in nics:
        name = (nic.interface_name or "").lower()
        kind = (nic.interface_type or "").lower()
        wireless = name.startswith(("wl", "wlan", "ath", "iwn")) or "wireless" in kind
        virtual = name.startswith(
            ("lo", "docker", "virbr", "veth", "br-", "tun", "tap")
        )
        if (
            nic.mac_address
            and nic.ipv4_address
            and nic.is_up
            and not (wireless or virtual)
        ):
            return nic.mac_address.lower()
    return None


def _mac_free(db: Session, mac: Optional[str]) -> bool:
    if not mac:
        return False
    return (
        db.query(models.HostInstallAssignment)
        .filter(models.HostInstallAssignment.mac_address == mac.lower())
        .first()
        is None
    )


def own_macs(db: Session, host: models.Host) -> set:
    return {
        n.mac_address.lower()
        for n in db.query(models.NetworkInterface).filter(
            models.NetworkInterface.host_id == host.id
        )
        if n.mac_address
    }


def _alive(host: models.Host) -> bool:
    return bool(host.active and host.last_access
                and jobs.now() - host.last_access < timedelta(minutes=15))  # fmt: skip


# --- rebuild ------------------------------------------------------------------


def _snapshot_bytes(db: Session, policy, name: Optional[str]) -> Optional[int]:
    row = transfer._snapshot_row(
        db, policy, name or ""
    )  # pylint: disable=protected-access
    return getattr(row, "bytes", None) if row is not None else None


def rebuild_facts(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session, host, policy, target, body: Dict[str, Any], disk_bytes=None,
) -> Dict[str, Any]:  # fmt: skip
    snapshots = {r.name for r in clones._good_snapshots(  # pylint: disable=protected-access
        db, policy, host)}  # fmt: skip
    mac = (body.get("mac") or "").lower() or None
    source = db.get(models.InstallSource, jobs.as_uuid(body.get("install_source_id")))
    return {
        "ubuntu": clones._is_ubuntu(host),  # pylint: disable=protected-access
        "x86_64": clones._is_x86_64(host),  # pylint: disable=protected-access
        "escrow_keyed": jobs.escrow_keyed(policy),
        "proxy": proxy.uses_proxy(target),
        "storage_ready": clones.ABILITY in jobs.storage_abilities(policy),
        "snapshot": body.get("snapshot") in snapshots,
        "keep_identity": body.get("identity", "keep") == "keep",
        # Rebuilding a live host onto its OWN machine is a reinstall of that
        # machine; onto another one, two live machines would be one host.
        "alive": _alive(host) and mac not in own_macs(db, host),
        "install_source": source is not None
        and source in install_sources(db, ubuntu_only=True),
        "mac": mac,
        "mac_free": _mac_free(db, mac),
        "disk_bytes": disk_bytes,
        "needed_bytes": _snapshot_bytes(db, policy, body.get("snapshot")),
    }


def rebuild_options(db: Session, host: models.Host) -> Dict[str, Any]:
    if engines() is None:
        raise PxeRefused("not_licensed", 402)
    try:
        policy, _target, _storage = clones._source(
            db, host
        )  # pylint: disable=protected-access
    except clones.CloneRefused as refused:
        return {"available": False, "refusal": refused.code}
    own = wired_mac(db, host) or next(
        (n.mac_address for n in db.query(models.NetworkInterface).filter(
            models.NetworkInterface.host_id == host.id) if n.mac_address), None)  # fmt: skip
    return {
        "available": True,
        "refusal": None,
        "alive": _alive(host),
        "snapshots": [r.name for r in clones._good_snapshots(  # pylint: disable=protected-access
            db, policy, host)][:100],  # fmt: skip
        "install_sources": [{"id": str(s.id), "name": s.name, "version": s.version}
                            for s in install_sources(db, ubuntu_only=True)],  # fmt: skip
        "machines": machines(db),
        "own_mac": own.lower() if own else None,
        "source": transfer.sheet(db, host),
        "wipe_sources": [{"id": str(s.id), "name": s.name}
                         for s in install_sources(db, ubuntu_only=False)],  # fmt: skip
        "wired_mac": wired_mac(db, host),
    }


def rebuild_check(db: Session, host: models.Host, body: Dict[str, Any]):
    eng = engines()
    if eng is None:
        raise PxeRefused("not_licensed", 402)
    try:
        policy, target, storage = clones._source(
            db, host
        )  # pylint: disable=protected-access
    except clones.CloneRefused as refused:
        raise PxeRefused(refused.code) from refused
    found = next((m for m in machines(db) if m["mac"] == (body.get("mac") or "").lower()),
                 None)  # fmt: skip
    refusal = eng[0].rebuild_refusal(rebuild_facts(
        db, host, policy, target, body, (found or {}).get("disk_bytes")))  # fmt: skip
    if refusal:
        raise PxeRefused(tenant_key.refusal_code(refusal, policy))
    if body.get(
        "identity", "keep"
    ) == "new" and not clones._name_free(  # pylint: disable=protected-access
        db, None, body.get("name") or ""
    ):
        raise PxeRefused("name_taken")
    return policy, target, storage


def keep_network_default(keep_identity: bool, own_machine: bool) -> bool:
    """A host rebuilt as itself onto its own machine gets its own network
    settings back from the snapshot; onto any other machine (or as a new
    host) it keeps the network the installer gave it."""
    return not (keep_identity and own_machine)


def keep_network(db: Session, host: models.Host, body: Dict[str, Any]) -> bool:
    """The operator's choice, else the default for where it goes."""
    value = body.get("keep_network")
    if isinstance(value, bool):
        return value
    own = (body.get("mac") or "").lower() in own_macs(db, host)
    return keep_network_default(body.get("identity", "keep") == "keep", own)


def rebuild(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session, actor: str, host: models.Host, body: Dict[str, Any],
    approved_by: Optional[str] = None, fleet_job_id=None,
) -> models.BackupRecovery:  # fmt: skip
    """Queue the storage host's seed for the machine (checked again)."""
    policy, target, storage = rebuild_check(db, host, body)
    keep = body.get("identity", "keep") == "keep"
    name = (host.fqdn or "").split(".")[0].lower() if keep else body["name"]
    enroll: Dict[str, str] = {}
    if keep:
        code, _expires = agent_reenroll.issue(host, actor)
        enroll["reenroll_code"] = code
    else:
        enroll["auto_approve_token"] = str(uuid.uuid4())
        token = clones._enrollment_token(host)  # pylint: disable=protected-access
        if token:
            enroll["enrollment_token"] = token
    run_id = str(uuid.uuid4())
    params = {
        "run_id": run_id, "policy_id": str(policy.id), "action": clones.ACTION,
        "snapshot": body["snapshot"], "name": name, "mac": body["mac"].lower(),
        "target": "metal", "identity": "keep" if keep else "new",
        "proxy": {"url": f"{proxy.base_url(target)}/v1/clone-{run_id}",
                  **proxy.trust(target)},
        "enroll": enroll, "hours": GRANT_HOURS, "needs_key": jobs.encrypted(policy),
    }  # fmt: skip
    network = keep_network(db, host, body)
    run = jobs._queue(  # pylint: disable=protected-access
        db, policy, storage.id, clones.ACTION, jobs.CommandType.BACKUP_RUN, params, actor,
        record={"source_host_id": str(host.id), "approved_by": approved_by,
                "keep_network": network},
    )  # fmt: skip
    return recovery.create(
        db, recovery.REBUILD if keep else recovery.MIGRATE, host,
        state=clones.SEEDING, requested_by=actor, policy_id=policy.id,
        snapshot=body["snapshot"], name=name, run_id=run.id, approved_by=approved_by,
        fleet_job_id=fleet_job_id,
        source_action=recovery.LEAVE if keep else (body.get("source_action") or "leave"),
        options={"mac": body["mac"].lower(), "target": "metal",
                 "own_machine": body["mac"].lower() in own_macs(db, host),
                 "install_source_id": body["install_source_id"],
                 "wipe_source_id": body.get("wipe_source_id"),
                 "keep_network": network},
    )  # fmt: skip


def _template_name(rec) -> str:
    return f"sysmanage-recovery-{rec.id}"


def _assign(db: Session, mac: str, source_id: str, hostname: str, template_id=None):
    """A per-MAC install assignment through the provisioning engine."""
    prov = engines()[1]
    payload = prov.InstallAssignmentCreate(
        mac_address=mac, install_source_id=source_id, hostname=hostname,
        finish_template_id=template_id, params={},
    )  # fmt: skip
    return prov.InstallCatalogService.create_assignment(payload, db, models)


def after_seed(db: Session, run, rec, seed: Optional[str]) -> None:
    """The storage host wrote the seed: serve it to the machine."""
    if rec is None:
        return
    if not seed or engines() is None:
        recovery.fail(rec, run.message or f"The rebuild's seed ended {run.status}")
        return
    opts = recovery.options(rec)
    template = models.ProvisioningTemplate(
        name=_template_name(rec),
        kind="autoinstall",
        body=seed,
        params={},
    )
    db.add(template)
    db.flush()
    try:
        made = _assign(
            db, opts["mac"], opts["install_source_id"], rec.name, template.id
        )
    except Exception as error:  # the engine's own message says why
        db.rollback()
        rec = db.get(models.BackupRecovery, rec.id)
        recovery.fail(rec, f"The machine could not be assigned the seed: {error}")
        _drop_template(db, rec)
        return
    rec.assignment_id = jobs.as_uuid(made["id"])
    source = db.get(models.Host, rec.source_host_id)
    if opts.get("own_machine") and source is not None and _alive(source):
        # The host itself is the machine: its agent reboots it into PXE.
        config_mgmt_dispatch.queue_command(db, source.id, "reboot_system", {})
    recovery.move(rec, WAITING_BOOT, f"Boot {opts['mac']} from the network")


def _drop_template(db: Session, rec) -> None:
    db.query(models.ProvisioningTemplate).filter(
        models.ProvisioningTemplate.name == _template_name(rec)
    ).delete(synchronize_session=False)


def _disarm(db: Session, assignment_id) -> Optional[models.HostInstallAssignment]:
    row = db.get(models.HostInstallAssignment, assignment_id) if assignment_id else None
    if row is not None and row.state in ("assigned", "building"):
        row.state = "installed"  # no further netboot installs
    return row


def _new_host(db: Session, rec) -> Optional[models.Host]:
    if rec.kind == recovery.REBUILD:
        host = db.get(models.Host, rec.source_host_id)
        spent = host is not None and not host.reenroll_code_hash
        return host if spent and recovery.reported_since(host, rec.updated_at) else None
    return (
        db.query(models.Host)
        .filter(
            (models.Host.fqdn == rec.name)
            | models.Host.fqdn.startswith(f"{rec.name}.", autoescape=True)
        )
        .filter(models.Host.approval_status == "approved")
        .first()
    )


def _advance(db: Session, rec, now) -> None:
    row = db.get(models.HostInstallAssignment, rec.assignment_id)
    if row is None:
        recovery.fail(rec, "The machine's install assignment is gone")
        _drop_template(db, rec)
        return
    if rec.state == WAITING_BOOT and row.state == "building":
        _disarm(db, rec.assignment_id)
        recovery.move(rec, INSTALLING, "Installing from the snapshot")
        return
    found = _new_host(db, rec) if rec.state == INSTALLING else None
    if found is not None:
        rec.new_host_id = found.id
        _drop_template(db, rec)
        recovery.new_host_up(db, rec)
    elif recovery.overdue(rec, now, INSTALL_HOURS):
        _disarm(db, rec.assignment_id)
        _drop_template(db, rec)
        recovery.fail(rec, "The machine did not come up from the snapshot in time")


def _cancel(db: Session, rec) -> None:
    _disarm(db, rec.assignment_id)
    _drop_template(db, rec)
    if rec.kind == recovery.REBUILD:
        host = db.get(models.Host, rec.source_host_id)
        if host is not None:
            agent_reenroll.cancel(host)


recovery.register(recovery.Steps(
    states=(WAITING_BOOT, INSTALLING), advance=_advance, cancel=_cancel,
))  # fmt: skip


# --- wipe the source -----------------------------------------------------------


def wipe_facts(db: Session, host: models.Host, source_id: Any) -> Dict[str, Any]:
    mac = wired_mac(db, host)
    source = (
        db.get(models.InstallSource, jobs.as_uuid(source_id)) if source_id else None
    )
    return {
        "provisioning": engines() is not None,
        "install_source": source is not None and bool(source.enabled),
        "alive": _alive(host),
        "wired_mac": mac,
        "mac_free": _mac_free(db, mac),
    }


def wipe_refusal(db: Session, host: models.Host, source_id: Any) -> Optional[str]:
    """Why the source cannot be wiped over PXE, or None (Enterprise)."""
    ops = module_loader.get_module(OPS_ENGINE)
    if not hasattr(ops, "wipe_refusal") or engines() is None:
        return "no_provisioning"
    return ops.wipe_refusal(wipe_facts(db, host, source_id))


def _wipe_start(db: Session, rec, source: models.Host, _now) -> None:
    opts = recovery.options(rec)
    why = wipe_refusal(db, source, opts.get("wipe_source_id"))
    if why:
        rec.source_state = "refused"
        recovery.move(rec, recovery.DONE, f"The source was left as it is ({why})")
        return
    mac = wired_mac(db, source)
    short = re.sub(r"[^a-z0-9-]+", "-", (source.fqdn or "host").split(".")[0].lower())
    spare = (short.strip("-")[:50] or "host") + "-spare"
    made = _assign(db, mac, opts["wipe_source_id"], spare)
    recovery.set_option(rec, wipe_assignment_id=made["id"], wipe_mac=mac)
    config_mgmt_dispatch.queue_command(db, source.id, "reboot_system", {})
    rec.source_state = "rebooting"
    rec.updated_at = jobs.now()
    logger.info("Recovery %s: %s reboots into PXE to be wiped", rec.id, source.fqdn)


def _wipe_advance(db: Session, rec, source: models.Host, now) -> None:
    assignment_id = jobs.as_uuid(recovery.options(rec).get("wipe_assignment_id"))
    row = db.get(models.HostInstallAssignment, assignment_id) if assignment_id else None
    if row is not None and row.state in ("building", "installed"):
        rec.source_state = "wiping"
        recovery.move(rec, recovery.DONE)
        return
    booted = getattr(source, "boot_time", None)
    came_back = (
        booted and booted > rec.updated_at and recovery.reported_since(source, booted)
    )
    if came_back or recovery.overdue(rec, now, WIPE_HOURS):
        # It booted from its own disk: never leave a wipe armed for later.
        if row is not None:
            db.delete(row)
        rec.source_state = "not_wiped"
        recovery.move(rec, recovery.DONE, "The source did not boot from the network; "
                                          "it was left as it is")  # fmt: skip


recovery.register_wipe(_wipe_start, _wipe_advance)
