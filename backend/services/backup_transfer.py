# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Restore a host's snapshot onto another enrolled host (ROADMAP 27.2,
Community).

The operator built a replacement by hand and enrolled it; this puts the
source's whole snapshot onto it:

1. ``perform`` -- the source's STORAGE host gets a ``transfer_grant`` run: a
   restate-proxy grant for that one restore of that one snapshot, read only,
   for a few hours.  Only the token's SHA-256 goes to it.
2. ``_after_grant`` -- the TARGET host gets a ``transfer`` run with the token:
   restate restores the whole snapshot into place ``as`` the target's own
   name, so the target keeps its identity (host name, machine-id, SSH host
   keys, its SysManage agent and token) -- and its own network settings
   unless the operator chose the snapshot's (``keep_network``) -- and the
   packages the snapshot had are put back at their versions.
3. ``_after_restore`` -- the target reboots (unless its disk asks for a
   passphrase at boot) and must report in again.
4. Then the source is left or shut down (``backup_recovery``).

The source is never touched before the target is back; a failed grant or
restore leaves it as it was.  Gated by the Restore Files role and audited;
held by four-eyes (kind ``restore_to``) when the tenant has it on.
"""

import hashlib
import json
import logging
import re
import secrets
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_clone as clones
from backend.services import backup_jobs as jobs
from backend.services import backup_proxy as proxy
from backend.services import backup_recovery as recovery
from backend.services import backup_tenant_key as tenant_key
from backend.services import config_mgmt_dispatch
from backend.websocket.messages import CommandType

logger = logging.getLogger(__name__)

KIND = recovery.RESTORE_TO
GRANT_ACTION = "transfer_grant"
ACTION = "transfer"
GRANTING = "granting"
RESTORING = "restoring"
REBOOTING = "rebooting"
GRANT_HOURS = 6
REBOOT_HOURS = 2
_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


class TransferRefused(Exception):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.status = status


def short_name(host: models.Host) -> Optional[str]:
    """The host name a restore ``as`` this host uses, or None."""
    name = (host.fqdn or "").split(".")[0].lower()
    return name if _NAME.match(name) else None


def _distro(host: models.Host) -> str:
    words = (host.platform_release or host.platform or "").split()
    return words[0].lower() if words else ""


def _source(db: Session, host: models.Host):
    """``(policy, target, storage host)``, or refused."""
    try:
        policy, target, storage = clones._source(  # pylint: disable=protected-access
            db, host
        )
    except clones.CloneRefused as refused:
        raise TransferRefused(refused.code) from refused
    if jobs.escrow_keyed(policy):
        raise TransferRefused(tenant_key.refusal_code("escrow_keyed", policy))
    if not proxy.uses_proxy(target):
        raise TransferRefused("no_proxy")
    if clones.ABILITY not in jobs.storage_abilities(policy):
        raise TransferRefused("storage_restate")
    return policy, target, storage


def _eligible(host: models.Host, source: models.Host, storage: models.Host) -> bool:
    return (
        host.id not in (source.id, storage.id)
        and bool(host.active)
        and getattr(host, "approval_status", "approved") == "approved"
        and bool(host.is_agent_privileged)
        and (host.platform or "").lower() == "linux"
        and _distro(host) == _distro(source)
        and short_name(host) is not None
    )


def targets(
    db: Session, source: models.Host, storage: models.Host
) -> List[models.Host]:
    """Hosts the source's snapshot can be restored onto."""
    rows = db.query(models.Host).filter(models.Host.active.is_(True)).all()
    return sorted((h for h in rows if _eligible(h, source, storage)),
                  key=lambda h: h.fqdn or "")  # fmt: skip


def _gib(num: Optional[int]) -> Optional[float]:
    return round(num / (1 << 30), 1) if num else None


def sheet(db: Session, host: models.Host) -> Dict[str, Any]:
    """The host's hardware and network as last seen: the checklist the
    replacement is matched against."""
    disks = (
        db.query(models.StorageDevice)
        .filter(models.StorageDevice.host_id == host.id)
        .all()
    )
    nics = (
        db.query(models.NetworkInterface)
        .filter(models.NetworkInterface.host_id == host.id)
        .all()
    )
    return {
        "fqdn": host.fqdn,
        "os": " ".join(p for p in (host.platform_release, host.machine_architecture) if p),
        "cpu": host.cpu_model,
        "cpus": host.cpu_threads or host.cpu_cores,
        "memory_mib": host.memory_total_mb,
        "disks": [{"name": d.device_name, "mount": d.mount_point,
                   "size_gib": _gib(d.total_size_bytes)}
                  for d in disks if d.total_size_bytes][:32],  # fmt: skip
        "nics": [{"name": n.interface_name, "mac": n.mac_address,
                  "ipv4": n.ipv4_address, "up": n.is_up}
                 for n in nics if n.mac_address][:32],  # fmt: skip
    }


def options(db: Session, source: models.Host) -> Dict[str, Any]:
    """What the dialog offers, or why nothing can be restored elsewhere."""
    try:
        policy, _target, storage = _source(db, source)
    except TransferRefused as refused:
        return {"available": False, "refusal": refused.code}
    found = targets(db, source, storage)
    return {
        "available": True,
        "refusal": None,
        "snapshots": [
            row.name for row in clones._good_snapshots(  # pylint: disable=protected-access
                db, policy, source)
        ][:100],  # fmt: skip
        "targets": [{"id": str(h.id), "fqdn": h.fqdn, "sheet": sheet(db, h),
                     "boot_unlock": bool(getattr(h, "boot_unlock_required", False))}
                    for h in found],  # fmt: skip
        "source": sheet(db, source),
    }


def _snapshot_row(db: Session, policy, name: str) -> Optional[models.BackupSnapshot]:
    return (
        db.query(models.BackupSnapshot)
        .filter(
            models.BackupSnapshot.policy_id == policy.id,
            models.BackupSnapshot.name == name,
            models.BackupSnapshot.gone_at.is_(None),
        )
        .first()
    )


def check(db: Session, source: models.Host, body: Dict[str, Any]):
    """``(policy, target, storage, host restored onto, snapshot row)``."""
    policy, target, storage = _source(db, source)
    onto = db.get(models.Host, jobs.as_uuid(body.get("target_host_id")))
    if onto is None or not _eligible(onto, source, storage):
        raise TransferRefused("no_target")
    good = {row.name for row in clones._good_snapshots(  # pylint: disable=protected-access
        db, policy, source)}  # fmt: skip
    row = _snapshot_row(db, policy, body.get("snapshot") or "")
    if row is None or row.name not in good:
        raise TransferRefused("no_snapshot")
    if not row.signed and not body.get("acknowledge_unsigned"):
        raise TransferRefused("unsigned")
    return policy, target, storage, onto, row


def keep_network(body: Dict[str, Any]) -> bool:
    """The host restored onto keeps its own network settings unless the
    operator chose the snapshot's (``keep_network: false``): it is another
    machine, and a fixed address the source had would put two live hosts
    on one address."""
    value = body.get("keep_network")
    return value if isinstance(value, bool) else True


def perform(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session, actor: str, source: models.Host, body: Dict[str, Any],
    approved_by: Optional[str] = None,
) -> models.BackupRecovery:  # fmt: skip
    """Queue the storage host's grant (checked again: things change while a
    request waits for its approver)."""
    policy, _target, storage, onto, row = check(db, source, body)
    token = "rsp_" + secrets.token_urlsafe(32)
    run = jobs._queue(  # pylint: disable=protected-access
        db, policy, storage.id, GRANT_ACTION, CommandType.BACKUP_RUN,
        {"policy_id": str(policy.id), "action": GRANT_ACTION, "snapshot": row.name,
         "token_sha256": hashlib.sha256(token.encode("ascii")).hexdigest(),
         "hours": GRANT_HOURS},
        actor,
    )  # fmt: skip
    reboot = bool(body.get("reboot", True)) and not getattr(
        onto, "boot_unlock_required", False
    )
    rec = recovery.create(
        db, KIND, source, state=GRANTING, requested_by=actor,
        policy_id=policy.id, target_host_id=onto.id, snapshot=row.name,
        name=onto.fqdn, run_id=run.id, approved_by=approved_by,
        source_action=body.get("source_action") or recovery.LEAVE,
        options={"packages": bool(body.get("packages", True)), "reboot": reboot,
                 "allow_unverified": not row.signed, "token": token,
                 "keep_network": keep_network(body)},
    )  # fmt: skip
    logger.info("Restore of %s (snapshot %s) onto %s queued as recovery %s",
                source.fqdn, row.name, onto.fqdn, rec.id)  # fmt: skip
    return rec


def _after_grant(db: Session, rec, run, _result) -> None:
    """The grant is written: the target restores through it."""
    opts = recovery.options(rec)
    token = opts.pop("token", None)
    rec.options = json.dumps(opts)
    policy = db.get(models.BackupPolicy, rec.policy_id)
    onto = db.get(models.Host, rec.target_host_id)
    target = jobs.target_of(db, policy) if policy is not None else None
    if run.status != "ok" or not token or onto is None or target is None:
        recovery.fail(rec, run.message or "The storage host did not grant the restore")
        return
    params = {
        "policy_id": str(policy.id), "action": ACTION, "snapshot": rec.snapshot,
        "grant_run_id": str(run.id),
        "proxy": {"url": f"{proxy.base_url(target)}/v1/xfer-{run.id}",
                  **proxy.trust(target)},
        "token": token, "as": short_name(onto), "packages": opts.get("packages", True),
        "allow_unverified": bool(opts.get("allow_unverified")),
        "keep_network": opts.get("keep_network", True) is not False,
        "needs_key": jobs.encrypted(policy),
    }  # fmt: skip
    if getattr(target, "sign_public_key", None):
        params["trusted_key"] = target.sign_public_key
    restore = jobs._queue(  # pylint: disable=protected-access
        db, policy, onto.id, ACTION, CommandType.BACKUP_RUN, params, rec.requested_by,
        record={"source_host_id": str(rec.source_host_id), "recovery_id": str(rec.id)},
    )  # fmt: skip
    rec.run_id = restore.id
    recovery.move(rec, RESTORING)


def _strip_token(run: models.BackupRun) -> None:
    params = json.loads(run.parameters or "{}")
    if isinstance(params, dict) and "token" in params:
        params.pop("token")
        run.parameters = json.dumps(params)


def _after_restore(db: Session, rec, run, _result) -> None:
    """The target restored the snapshot (or did not): reboot it, or fail."""
    _strip_token(run)
    if run.status != "ok":
        recovery.fail(rec, run.message or f"The restore ended {run.status}")
        return
    onto = db.get(models.Host, rec.target_host_id)
    if onto is None:
        recovery.fail(rec, "The host restored onto no longer exists")
        return
    if recovery.options(rec).get("reboot"):
        config_mgmt_dispatch.queue_command(db, onto.id, "reboot_system", {})
        recovery.move(rec, REBOOTING)
        return
    recovery.new_host_up(db, rec)


def _advance(db: Session, rec, now) -> None:
    """Rebooting: back once it booted after the reboot was sent and reported."""
    if rec.state != REBOOTING:
        if recovery.overdue(rec, now):
            _cancel(db, rec)  # the token goes, wherever it still is
            recovery.fail(rec, "No result came back from this step")
        return
    onto = db.get(models.Host, rec.target_host_id)
    sent = rec.updated_at
    booted = getattr(onto, "boot_time", None) if onto is not None else None
    if booted and booted > sent and recovery.reported_since(onto, booted):
        recovery.new_host_up(db, rec)
    elif recovery.overdue(rec, now, REBOOT_HOURS):
        recovery.fail(rec, "The host did not report in after its reboot; the source "
                           "was left as it is")  # fmt: skip


def _cancel(db: Session, rec) -> None:
    opts = recovery.options(rec)
    if opts.pop("token", None):
        rec.options = json.dumps(opts)
    run = db.get(models.BackupRun, rec.run_id) if rec.run_id else None
    if run is not None:
        _strip_token(run)


def _after_run(db: Session, rec, run, result) -> None:
    if rec.state == GRANTING:
        _after_grant(db, rec, run, result)
    elif rec.state == RESTORING:
        _after_restore(db, rec, run, result)


recovery.register(
    recovery.Steps(
        states=(GRANTING, RESTORING, REBOOTING),
        advance=_advance,
        after_run=_after_run,
        cancel=_cancel,
    )
)
