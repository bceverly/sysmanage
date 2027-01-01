# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An off-site copy brought onto the post-quantum key after its source's
rekey (ROADMAP 28.18, restate 6.0.0.10 ``copy_rewrap``).

A rekey changes only each file's head, so the off-site copy (another storage
host's repository, backup_replicas) still holds the same data wrapped to the
older OpenPGP keys.  From restate 6.0.0.10, ``copy`` from the rekeyed
repository brings it across: each file the copy holds whose data is the
source's gets the source's new header, and a rekeyed index the source's
signatures.  No secret key; kilobytes are sent.  A file whose data differs
is refused ("there already, and not the same") and reported.

Through restate-proxy that is a rekey session after the copy's, so while
the copy is brought across its grant on the off-site proxy reads
``operations = append, rekey`` and ``rekey_to`` the policy's post-quantum
key id -- only where the off-site storage host's restate takes those grant
keys (``rekey_undo`` implies ``rekey_to``; an older proxy refuses a grant
with a key it does not know).  An administrator starts it from the host's
Encryption panel ("Bring the replica across"); then:

1. the off-site storage host takes the grant with the rekey (configure);
2. the source storage host copies each snapshot the copy holds, again,
   oldest first (one run each, counted: ``rewrapped``, ``staged``);
3. what the off-site proxy staged, where its account cannot replace a file
   of a protected repository, is put in place as root on the off-site
   storage host (``restate rekey --apply``, under the copy's client);
4. a du of the copy must say every file is post-quantum (``wrapping``
   "post-quantum", ``unreadable_files`` 0), and a keyless ``check
   --metadata-only`` that it is whole (it also catches a proxy older than
   6.0.0.10, which rewraps without writing the pack sums); then the rekey
   leaves the grant again.  ``wrapping`` "none" counts only for an
   unencrypted repository: an encrypted one whose files are all
   passphrase-only reads "none" too.

When the du still finds older keys ("mixed"), the panel says which case it
is: files the off-site proxy staged that were not put in place (asking
again runs the apply and the du once more), or snapshots the copy holds that
the source no longer has, listed by name: prune them on the copy, or rekey
the copy through its proxy with the old secret key (the packs only those
snapshots use stay OpenPGP until then).

A copy run that fails stops the step there, shown with restate's message;
asking again goes on with the snapshots not yet brought across.  Nothing
here needs the license: it only makes an existing copy safer.
"""

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, cast

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_key_kinds
from backend.services import backup_proxy as proxy
from backend.services import backup_replicas as replicas
from backend.services import backup_tenant_rewrap as rewrap
from backend.websocket.messages import CommandType

logger = logging.getLogger(__name__)

SOURCE_ABILITY = "copy_rewrap"  # the source storage host's restate
HOLDER_ABILITY = "rekey_undo"  # the off-site storage host's: rekey_to, apply
AGENT_APPLY = "rekey_apply"
APPLY = replicas.run_action(AGENT_APPLY)  # "off_rekey_apply"
DU = replicas.run_action("du")
CHECK = replicas.run_action("check")
POST_QUANTUM = "post-quantum"
UNENCRYPTED = "none"

(UNAVAILABLE, OLD_KEYS, WAITING, COPYING, COPY_FAILED, APPLYING, APPLY_FAILED,
 CONFIRMING, STILL_MIXED, CHECK_FAILED, DONE) = (
    "unavailable", "old_keys", "waiting", "copying", "copy_failed", "applying",
    "apply_failed", "confirming", "still_mixed", "check_failed", "done",
)  # fmt: skip
_RUNNING = (WAITING, COPYING, APPLYING, CONFIRMING)


class RewrapRefused(Exception):
    """The copy cannot be brought across now; ``code`` says why."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _key_id(policy: models.BackupPolicy) -> Optional[str]:
    public = getattr(policy, "encrypt_public_key", None)
    if not backup_key_kinds.is_pq_public(public):
        return None
    return backup_key_kinds.pq_key_id(public)


def unavailable(
    db: Session, policy: models.BackupPolicy, row: models.BackupReplica
) -> Optional[str]:
    """Why the copy cannot be brought across now (a code), or None."""
    if getattr(policy, "rekey_checked_at", None) is None or _key_id(policy) is None:
        return "not_rekeyed"
    if SOURCE_ABILITY not in jobs.storage_abilities(policy):
        return "source_restate"
    if HOLDER_ABILITY not in replicas.names(getattr(row, "abilities", None)):
        return "replica_restate"
    if rewrap.wanted(policy) and rewrap.ABILITY not in replicas.names(
        getattr(row, "abilities", None)
    ):
        # Moved onto the tenant's key with ``rekey --rewrap`` (6.0.0.15):
        # the copy's headers sealed to SysManage's post-quantum key move only
        # through a proxy that takes a rewrap; never skipped in silence.
        return "replica_rewrap"
    if not proxy.uses_proxy(db.get(models.BackupTarget, row.target_id)):
        return "no_proxy"
    if not row.prepared_at or not row.token_sha256:
        return "not_ready"
    return None


def _active(row: models.BackupReplica, policy: models.BackupPolicy) -> bool:
    """Asked for since the policy's latest rekey read back, and not done."""
    asked = getattr(row, "rewrap_requested_at", None)
    rekeyed = getattr(policy, "rekey_checked_at", None)
    return (
        asked is not None
        and rekeyed is not None
        and asked >= rekeyed
        and getattr(row, "rewrap_checked_at", None) is None
    )


def _done(row: models.BackupReplica) -> bool:
    finished = getattr(row, "rewrap_checked_at", None)
    asked = getattr(row, "rewrap_requested_at", None)
    return finished is not None and asked is not None


def grant(row: models.BackupReplica, policy: models.BackupPolicy) -> Dict[str, Any]:
    """What the copy's grant on the off-site proxy adds while it is brought
    across: the rekey, to the policy's post-quantum key -- only where that
    proxy takes the keys (the grant-keys gate)."""
    key_id = _key_id(policy)
    if not _active(row, policy) or key_id is None:
        return {}
    if HOLDER_ABILITY not in replicas.names(getattr(row, "abilities", None)):
        return {}
    return {"operations": ["append", "rekey"], "rekey_to": [key_id]}


def _runs(db: Session, row: models.BackupReplica, action: str, since) -> List[Any]:
    """The row's runs of ``action`` queued since ``since``, newest first."""
    if since is None:
        return []
    found = (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.policy_id == row.policy_id,
            models.BackupRun.action == action,
            models.BackupRun.queued_at >= since,
        )
        .order_by(models.BackupRun.queued_at.desc())
        .all()
    )
    return [run for run in found if _params(run).get("replica_id") == str(row.id)
            or _params(run).get("policy_id") == str(row.id)]  # fmt: skip


def _params(run: Any) -> Dict[str, Any]:
    try:
        value = json.loads(run.parameters or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _result(run: Any) -> Dict[str, Any]:
    if run is None or not run.result:
        return {}
    try:
        value = json.loads(run.result)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _latest_copy(db: Session, row) -> Optional[models.BackupRun]:
    for run in _runs(db, row, replicas.COPY, row.rewrap_requested_at):
        if _params(run).get("rewrap") is True:
            return run
    return None


def _first(runs: List[Any]) -> Optional[models.BackupRun]:
    return runs[0] if runs else None


def todo(db: Session, row: models.BackupReplica) -> List[str]:
    """The snapshots the copy holds that are still to be brought across,
    oldest first: each the source still has (the copy is from it)."""
    live: List[Any] = (
        db.query(models.BackupSnapshot.name)
        .filter(
            models.BackupSnapshot.policy_id == row.policy_id,
            models.BackupSnapshot.gone_at.is_(None),
        )
        .all()
    )
    held = set(replicas.names(row.snapshots))
    done = set(replicas.names(getattr(row, "rewrap_done", None)))
    return sorted({name for (name,) in live if name in held and name not in done})


def _pending(run: Optional[models.BackupRun]) -> bool:
    return run is not None and run.status in jobs.PENDING


def _ok(run: Optional[models.BackupRun]) -> bool:
    if run is None or run.status != "ok":
        return False
    result = _result(run)
    return not result.get("failed") and result.get("stopped") is not True


def wrapping(run: Optional[models.BackupRun]) -> Optional[Dict[str, Any]]:
    """How a du of the copy found its files wrapped (restate's ``du``)."""
    usage = _result(run).get("du")
    if run is None or not isinstance(usage, dict):
        return None
    found = {key: usage.get(key)
             for key in ("wrapping", "post_quantum_files", "openpgp_files",
                         "unreadable_files")}  # fmt: skip
    found["keys"] = sorted(rewrap.key_ids(usage) or [])
    return found


def _whole(
    policy: Optional[models.BackupPolicy], run: Optional[models.BackupRun]
) -> bool:
    """A du that proves the copy holds no older keys: every file
    post-quantum and none unreadable; "none" only where the repository is
    not encrypted at all."""
    found = wrapping(run) if run is not None and run.status == "ok" else None
    if not found or found.get("unreadable_files") != 0:
        return False
    kind = found.get("wrapping")
    if kind == POST_QUANTUM and policy is not None and rewrap.wanted(policy):
        # Post-quantum before the move too: only the tenant's key id named
        # proves it (restate 6.0.0.15's du lists the keys).
        return rewrap.unproven(_result(run), _key_id(policy)) is None
    if kind == POST_QUANTUM:
        return True
    return kind == UNENCRYPTED and policy is not None and not jobs.encrypted(policy)


def extra_snapshots(db: Session, row: models.BackupReplica) -> List[str]:
    """Snapshots the copy holds (its latest du) that the source no longer
    has: a copy cannot bring those across, so their packs keep older keys."""
    rows: List[Any] = db.query(models.BackupSnapshot.name).filter(
        models.BackupSnapshot.policy_id == row.policy_id,
        models.BackupSnapshot.gone_at.is_(None)).all()  # fmt: skip
    live: Set[str] = {str(found[0]) for found in rows}
    return sorted(set(replicas.names(cast(Optional[str], row.snapshots))) - live)


def mixed(db: Session, row: models.BackupReplica) -> Dict[str, Any]:
    """Why the copy still holds older keys after it was brought across."""
    return {
        "staged": getattr(row, "rewrap_staged", None) or 0,
        "extra_snapshots": extra_snapshots(db, row),
    }


def _policy(db: Session, row) -> Optional[models.BackupPolicy]:
    return db.get(models.BackupPolicy, row.policy_id)


def _confirm_phase(db: Session, row, since) -> str:
    """After the copies (and the apply): a du that finds every file
    post-quantum, then a keyless check."""
    du = _first(_runs(db, row, DU, since))
    if du is None or _pending(du):
        return CONFIRMING
    if not _whole(_policy(db, row), du):
        return STILL_MIXED
    check = _first(_runs(db, row, CHECK, du.queued_at))
    if check is None or _pending(check):
        return CONFIRMING
    return CHECK_FAILED if check.status != "ok" else CONFIRMING


def _copy_phase(db: Session, row) -> Optional[str]:
    """While snapshots are copied again: the phase, or None once done."""
    copy = _latest_copy(db, row)
    if _pending(copy):
        return COPYING
    if copy is not None and copy.status != "ok":
        return COPY_FAILED
    if todo(db, row):
        return COPYING if copy is not None or _granted(row) else WAITING
    return None


def _granted(row: Any) -> bool:
    """The off-site storage host has the job files with the rekey grant."""
    return bool((row.acked_version or 0) >= row.config_version)


def _apply_phase(db: Session, row) -> Optional[str]:
    if not (getattr(row, "rewrap_staged", None) or 0):
        return None
    apply = _first(_runs(db, row, APPLY, row.rewrap_requested_at))
    if apply is None or _pending(apply):
        return APPLYING
    return None if _ok(apply) else APPLY_FAILED


def phase(db: Session, policy: models.BackupPolicy, row: models.BackupReplica) -> str:
    """Where bringing the copy across is."""
    if not _active(row, policy):
        rekeyed = getattr(policy, "rekey_checked_at", None)
        if _done(row) and rekeyed is not None and row.rewrap_requested_at >= rekeyed:
            return DONE
        return UNAVAILABLE if unavailable(db, policy, row) else OLD_KEYS
    copying = _copy_phase(db, row)
    if copying is not None:
        return copying
    applying = _apply_phase(db, row)
    if applying is not None:
        return applying
    last = _latest_copy(db, row)
    since = last.queued_at if last is not None else row.rewrap_requested_at
    apply = _first(_runs(db, row, APPLY, row.rewrap_requested_at))
    if apply is not None and apply.queued_at > since:
        since = apply.queued_at
    return _confirm_phase(db, row, since)


def request(db: Session, policy: models.BackupPolicy, row: Any, now: datetime) -> None:
    """Bring the copy across (or go on after a failure): the rekey joins its
    grant, then the copies start once the off-site storage host has it."""
    why = unavailable(db, policy, row)
    if why is not None:
        raise RewrapRefused(why)
    if _active(row, policy):
        if phase(db, policy, row) in _RUNNING:
            raise RewrapRefused("busy")
    else:
        row.rewrap_done = "[]"  # type: ignore[assignment]  # classic Column attribute; a str at runtime
        row.rewrap_staged = 0  # type: ignore[assignment]  # classic Column attribute; an int at runtime
    row.rewrap_requested_at = now  # type: ignore[assignment]  # classic Column attribute; a datetime at runtime
    row.rewrap_checked_at = None  # type: ignore[assignment]  # classic Column attribute; a datetime at runtime
    row.config_version += 1  # the grant now takes the rekey
    row.updated_at = now  # type: ignore[assignment]  # classic Column attribute; a datetime at runtime


def _queue_apply(db: Session, row: models.BackupReplica) -> None:
    holder = db.get(models.BackupTarget, row.target_id)
    if holder is None or not holder.storage_host_id:
        return
    policy = db.get(models.BackupPolicy, row.policy_id)
    if policy is None:
        return
    jobs.queue_command(
        db, policy, holder.storage_host_id, APPLY, CommandType.BACKUP_RUN,
        {"policy_id": str(row.id), "action": AGENT_APPLY,
         "client": replicas.client(row)},
        record={"replica_id": str(row.id)},
    )  # fmt: skip


def _next_confirmation(db: Session, row) -> None:
    """The du, then -- once it found every file post-quantum -- the check."""
    du = _first(_runs(db, row, DU, row.rewrap_requested_at))
    last = _latest_copy(db, row)
    if du is None or (last is not None and du.queued_at < last.queued_at):
        replicas.queue_offsite(db, row, "du")
        return
    if _pending(du) or not _whole(_policy(db, row), du):
        return
    if not _runs(db, row, CHECK, du.queued_at):
        replicas.queue_offsite(db, row, "check")


def advance(db: Session, row: models.BackupReplica) -> None:
    """The next step of bringing the copy across, when it is under way and
    nothing of the copy's is running."""
    policy = db.get(models.BackupPolicy, row.policy_id)
    if policy is None or not _active(row, policy) or not _granted(row):
        return
    if unavailable(db, policy, row) is not None or replicas.busy(db, row):
        return
    now = phase(db, policy, row)
    if now in (COPYING, WAITING):
        left = todo(db, row)
        if left:
            replicas.queue_copy(db, row, left[0], rewrap=True)
    elif now == APPLYING:
        _queue_apply(db, row)
    elif now == CONFIRMING:
        _next_confirmation(db, row)


def _count(result: Dict[str, Any], key: str) -> int:
    value = result.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _record_copy(row, run: models.BackupRun, result: Dict[str, Any]) -> None:
    """One snapshot brought across: its name and what the proxy staged."""
    name = _params(run).get("snapshot")
    if run.status != "ok" or not isinstance(name, str):
        logger.error("Off-site copy %s: bringing snapshot %s across ended %s: %s",
                     row.id, name, run.status, run.message)  # fmt: skip
        return
    found = result.get("copy")
    copy: Dict[str, Any] = found if isinstance(found, dict) else result
    done = set(replicas.names(row.rewrap_done)) | {name}
    row.rewrap_done = json.dumps(sorted(done))
    row.rewrap_staged = (row.rewrap_staged or 0) + _count(copy, "staged")
    logger.info("Off-site copy %s: snapshot %s brought across (%d rewrapped, %d "
                "staged)", row.id, name, _count(copy, "rewrapped"),
                _count(copy, "staged"))  # fmt: skip


def _confirmed(db: Session, row, run: Any) -> bool:
    """A good keyless check after a du that found every file post-quantum."""
    if run.action != CHECK or run.status != "ok":
        return False
    du = _first(_runs(db, row, DU, row.rewrap_requested_at))
    return bool(
        du is not None
        and du.queued_at <= run.queued_at
        and _whole(_policy(db, row), du)
    )


def after(db: Session, row, run: models.BackupRun, result: Dict[str, Any]) -> None:
    """What follows an off-site run while the copy is brought across."""
    policy = db.get(models.BackupPolicy, row.policy_id)
    if policy is None or not _active(row, policy):
        return
    if run.action == replicas.COPY and _params(run).get("rewrap") is True:
        _record_copy(row, run, result)
    elif run.action == APPLY and not _ok(run):
        logger.error("Off-site copy %s: putting the rekeyed files in place ended "
                     "%s: %s", row.id, run.status, run.message)  # fmt: skip
    elif _confirmed(db, row, run) and not todo(db, row):
        row.rewrap_checked_at = jobs.now()
        row.config_version += 1  # the rekey leaves the copy's grant again
        logger.info("Off-site copy %s is on the post-quantum key and whole", row.id)
        return
    advance(db, row)


def _message(db: Session, row) -> Optional[str]:
    """restate's message of the step that failed, for the panel."""
    for run in (
        _latest_copy(db, row),
        _first(_runs(db, row, APPLY, row.rewrap_requested_at)),
        _first(_runs(db, row, CHECK, row.rewrap_requested_at)),
    ):
        if run is not None and run.status not in jobs.PENDING and run.status != "ok":
            return str(run.message) if run.message else None
    return None


# restate's header of a file sealed to a post-quantum key: ML-KEM-1024 and
# X448 ciphertexts, the wrapped data key and framing, rounded up.
HEADER_BYTES = 4096
PACK_BYTES = 4 << 20  # restate's target pack size, for the file estimate
# Why a copy cannot be brought across that a fresh copy still solves.
_FRESH_FIXES = ("source_restate", "replica_restate", "replica_rewrap", "no_proxy")


def cost(policy: models.BackupPolicy, row: Any) -> Dict[str, Any]:
    """What each way out costs, stated before anyone asks for it (28.5).
    Bringing it across sends each file's new header only; a fresh copy
    sends the whole repository again and needs room for it beside the old
    copy until the off-site storage host's administrator removes that.
    Both go between two storage hosts: no cloud storage class, so no
    early-deletion or retrieval charge, only the network transfer."""
    held = int(getattr(row, "repository_bytes", None) or 0)
    whole = int(getattr(policy, "repository_bytes", None) or held)
    files = max(whole // PACK_BYTES, 1)  # an estimate: restate's packs
    return {
        "across_bytes": files * HEADER_BYTES,
        "across_files": files,
        "fresh_bytes": whole,
        "early_deletion_usd": 0.0,
        "retrieval_usd": 0.0,
    }


def fresh_unavailable(
    db: Session, policy: models.BackupPolicy, row: Any
) -> Optional[str]:
    """Why a fresh copy cannot start now (a code), or None: the copy cannot
    be brought across, and the source is on its post-quantum key."""
    if getattr(policy, "rekey_checked_at", None) is None or _key_id(policy) is None:
        return "not_rekeyed"
    if unavailable(db, policy, row) not in _FRESH_FIXES:
        return "across"  # bring it across instead: kilobytes, not the repository
    if replicas.busy(db, row):
        return "busy"
    return None


def fresh_copy(
    db: Session, policy: models.BackupPolicy, row: Any, now: datetime
) -> str:
    """Copy the rekeyed repository again into a NEW directory on the
    off-site storage host (every file there post-quantum from the start).
    The old copy stays where it is, stopped, until that host's
    administrator removes it; its restore points are no longer offered.
    Returns the new directory."""
    why = fresh_unavailable(db, policy, row)
    if why is not None:
        raise RewrapRefused(why)
    base = replicas.fresh_base(row.repo_dir)
    row.repo_dir = f"{base}{replicas.FRESH_MARK}{now:%Y%m%d}"
    row.prepared_at = None  # type: ignore[assignment]  # classic Column attribute; the new directory is made first
    row.snapshots = "[]"  # type: ignore[assignment]  # classic Column attribute; a str at runtime
    row.pruned = "[]"  # type: ignore[assignment]  # classic Column attribute; a str at runtime
    row.newest_snapshot = None  # type: ignore[assignment]  # classic Column attribute
    row.newest_at = None  # type: ignore[assignment]  # classic Column attribute
    row.rewrap_requested_at = now  # type: ignore[assignment]  # classic Column attribute; a datetime at runtime
    row.rewrap_checked_at = now  # type: ignore[assignment]  # nothing to bring across: a fresh copy
    row.config_version += 1  # type: ignore[assignment]  # classic Column attribute; an int at runtime
    row.updated_at = now  # type: ignore[assignment]  # classic Column attribute; a datetime at runtime
    # The backed-up host's read grant names the directory.
    policy.config_version += 1  # type: ignore[assignment]  # classic Column attribute; an int at runtime
    logger.info(
        "Off-site copy %s starts afresh in %s after the rekey", row.id, row.repo_dir
    )
    return str(row.repo_dir)


def view(db: Session, policy: models.BackupPolicy) -> List[Dict[str, Any]]:
    """Each off-site copy of the policy, for the Encryption panel."""
    out = []
    for row in replicas.rows(db, policy):
        holder = db.get(models.BackupTarget, row.target_id)
        left = todo(db, row)
        done = replicas.names(getattr(row, "rewrap_done", None))
        asked = getattr(row, "rewrap_requested_at", None)
        finished = getattr(row, "rewrap_checked_at", None)
        out.append({
            "id": str(row.id),
            "target": holder.name if holder else None,
            "state": phase(db, policy, row),
            "reason": unavailable(db, policy, row),
            "done": len(done),
            "total": len(done) + len(left),
            "staged": getattr(row, "rewrap_staged", None) or 0,
            "requested_at": asked.isoformat() if asked else None,
            "checked_at": finished.isoformat() if finished else None,
            "wrapping": wrapping(_first(_runs(db, row, DU, asked))) if asked else None,
            "message": _message(db, row) if asked else None,
            "cost": cost(policy, row),
            "fresh_reason": fresh_unavailable(db, policy, row),
        })  # fmt: skip
        if out[-1]["state"] == STILL_MIXED:
            out[-1]["mixed"] = mixed(db, row)
    return out
