# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Moving an existing repository onto its post-quantum key (ROADMAP 28.18,
restate 5.5 ``rekey``; Pro+ backup_engine).

A key rotation to a post-quantum key (backup_engine) seals every NEW file to
it; the files written before stay wrapped to the older RSA keys -- exactly
what "harvest now, decrypt later" targets.  restate's rekey rewraps each of
them to the new key without touching the data.  The flow, started by an
administrator (Manage Backups) from the host's Encryption panel:

1. ``preview`` (optional): a dry run on the host, through the proxy with a
   read session and no key -- files, bytes and their ages left to rewrap.
2. ``start``: ``rekey_requested_at`` is set; the storage host's grant for
   the host then allows a rekey to the policy's post-quantum key id
   (``operations = rekey`` + ``rekey_to``).  Once the storage host has
   acknowledged that grant, the tick queues the rekey on the HOST (it holds
   its keys for one job at a time; the storage host never does), with the
   old keys and -- for a target that signs -- the signer's keys: a rekey
   rewrites each snapshot's index, and restate signs it again with each kind
   it was signed with.  It never drops a signature.  Exit 3 (some files
   failed) leaves it resumable: ``start`` again goes on from there.
2b. A repository SysManage prepared is append-only, and ``restate protect``
   makes its finished files root-owned and immutable, so the proxy's
   account cannot replace them (restate 6.0): the proxy stages each new
   header instead and the host's run counts it ``staged``.  Then the
   storage host puts them in place as root (``rekey_apply``, restate
   ``rekey --apply``): under the prune lock, each file checked again
   against the undo journal, its owner, mode and flags kept; a file changed
   since it was staged is refused and stays staged.  A failed or partial
   apply stops the flow there (``apply_failed``), with restate's counts;
   ``start`` again rekeys and applies what is left.
3. A good rekey is followed by ``rekey_check``: a full-read check on the
   host with the post-quantum key ALONE (backup_key_release), so any file
   still wrapped to RSA fails it.  A good check sets ``rekey_checked_at``
   and the rekey leaves the grant again (the proxy's own advice).
4. The proxy kept every key packet it replaced in its undo journal, which
   still holds the RSA-wrapped session keys.  The operator is asked to
   remove it (``drop-undo``); the storage host runs restate's ``drop_undo``,
   which refuses while any file is still on OpenPGP.

Gates (every one is restate's own contract, never a version guess): the
policy's current key is post-quantum; the host reports ``rekey`` (restate
5.5 ``encryption.rekey_resign``); the storage host reports ``rekey_undo``
(its restate and restate-proxy 5.5, ``rekey_to`` in the proxy's grant keys);
the target is on restate-proxy; the Pro+ engine is loaded (it made the key
and holds the signer's).  The off-site copy of a repository is NOT rekeyed
here: it stays as it was (shown, so nobody believes otherwise).
"""

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_key_kinds
from backend.services import backup_proxy as proxy
from backend.services import backup_signing
from backend.websocket.messages import CommandType

logger = logging.getLogger(__name__)

PREVIEW = "rekey_preview"  # run action; the agent's action is ``rekey``
REKEY = "rekey"
CHECK = "rekey_check"  # run action; the agent's action is ``verify``
DROP_UNDO = "rekey_drop_undo"
APPLY = "rekey_apply"  # the storage host's root apply of what was staged
HOST_ABILITY = "rekey"
STORAGE_ABILITY = "rekey_undo"
ACTIONS = (PREVIEW, REKEY, APPLY, CHECK, DROP_UNDO)

(UNAVAILABLE, IDLE, PREVIEWING, WAITING, RUNNING, FAILED, APPLYING,
 APPLY_FAILED, CHECKING, CHECK_FAILED, UNDO_PENDING, DROPPING, DROP_FAILED,
 DONE) = (
    "unavailable", "idle", "previewing", "waiting", "running", "failed",
    "applying", "apply_failed", "checking", "check_failed", "undo_pending",
    "dropping", "drop_failed", "done",
)  # fmt: skip


def _engine():
    return module_loader.get_module("backup_engine")


def target_key_id(policy: models.BackupPolicy) -> Optional[str]:
    """The 16-hex id of the policy's current post-quantum key, or None when
    its current key is an OpenPGP one (or there is none)."""
    public = getattr(policy, "encrypt_public_key", None)
    if not backup_key_kinds.is_pq_public(public):
        return None
    return backup_key_kinds.pq_key_id(public)


def unavailable(db: Session, policy: Optional[models.BackupPolicy]) -> Optional[str]:
    """Why the rekey cannot be offered for this policy (a code), or None."""
    if policy is None or not jobs.encrypted(policy):
        return "not_encrypted"
    if _engine() is None:
        return "no_engine"
    if target_key_id(policy) is None:
        return "not_post_quantum"
    if HOST_ABILITY not in jobs.abilities(policy):
        return "host_restate"
    if not proxy.uses_proxy(backup_signing.target_of(db, policy)):
        return "no_proxy"
    if STORAGE_ABILITY not in jobs.storage_abilities(policy):
        return "storage_restate"
    return None


def grant_rekey_to(policy: models.BackupPolicy) -> List[str]:
    """The key ids the host's grant may rekey to: the policy's post-quantum
    key while a rekey is asked for and not yet read back, and only when the
    storage host's proxy takes it (``rekey_undo`` implies ``rekey_to``)."""
    if getattr(policy, "rekey_requested_at", None) is None:
        return []
    if getattr(policy, "rekey_checked_at", None) is not None:
        return []
    if STORAGE_ABILITY not in jobs.storage_abilities(policy):
        return []
    key_id = target_key_id(policy)
    return [key_id] if key_id else []


def _runs(db: Session, policy: models.BackupPolicy, action: str):
    return (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.policy_id == policy.id,
            models.BackupRun.action == action,
        )
        .order_by(models.BackupRun.queued_at.desc())
    )


def _latest(
    db: Session, policy: models.BackupPolicy, action: str, since=None
) -> Optional[models.BackupRun]:
    query = _runs(db, policy, action)
    if since is not None:
        query = query.filter(models.BackupRun.queued_at >= since)
    return query.first()


def _iso(when: Optional[datetime]) -> Optional[str]:
    return when.isoformat() if when is not None else None


def _result(run: Optional[models.BackupRun]) -> Optional[Dict[str, Any]]:
    """restate's rekey result as the run stored it (counts and ages only)."""
    if run is None or not getattr(run, "result", None):
        return None
    try:
        data = json.loads(run.result)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    keep = ("files", "bytes", "already_post_quantum", "passphrase_only", "failed",
            "signed_snapshots", "resigned", "unkeyed_openpgp",
            "unkeyed_post_quantum", "ages", "oldest", "newest", "removed",
            "staged", "already", "pruned", "signatures_dropped",
            "stopped")  # fmt: skip
    return {key: data[key] for key in keep if key in data}


def _run_view(run: Optional[models.BackupRun]) -> Optional[Dict[str, Any]]:
    if run is None:
        return None
    return {
        "status": run.status,
        "queued_at": _iso(run.queued_at),
        "finished_at": _iso(run.finished_at),
        "message": run.message,
        "result": _result(run),
    }


def _pending(run: Optional[models.BackupRun]) -> bool:
    return run is not None and run.status in jobs.PENDING


def _undo_phase(db: Session, policy: models.BackupPolicy) -> str:
    """After a good read-back: the undo journal's removal."""
    drop = _latest(db, policy, DROP_UNDO, policy.rekey_checked_at)
    if drop is None:
        return UNDO_PENDING
    return DROPPING if _pending(drop) else DROP_FAILED


def _run_phase(db: Session, policy: models.BackupPolicy) -> str:
    """Once started: the grant, the host's run, then the read-back."""
    since = policy.rekey_requested_at
    check = _latest(db, policy, CHECK, since)
    if check is not None:
        return CHECKING if _pending(check) else CHECK_FAILED
    apply = _latest(db, policy, APPLY, since)
    if apply is not None:
        return APPLYING if _pending(apply) else APPLY_FAILED
    run = _latest(db, policy, REKEY, since)
    if run is None:
        return WAITING  # the grant first, then the run (tick)
    return RUNNING if _pending(run) else FAILED


def _phase(db: Session, policy: models.BackupPolicy) -> str:
    """Where the flow is, from the policy's marks and its runs."""
    if policy.rekey_undo_dropped_at is not None:
        return DONE
    if policy.rekey_checked_at is not None:
        return _undo_phase(db, policy)
    if policy.rekey_requested_at is None:
        return PREVIEWING if _pending(_latest(db, policy, PREVIEW)) else IDLE
    return _run_phase(db, policy)


def state(db: Session, policy: Optional[models.BackupPolicy]) -> Dict[str, Any]:
    """The rekey flow for the host's Encryption panel."""
    why = unavailable(db, policy)
    out: Dict[str, Any] = {"state": UNAVAILABLE, "reason": why}
    if policy is None or (why is not None and policy.rekey_requested_at is None
                          and policy.rekey_checked_at is None):  # fmt: skip
        return out
    target = backup_signing.target_of(db, policy)
    out.update({
        "state": _phase(db, policy),
        "key_id": target_key_id(policy),
        "requested_at": _iso(policy.rekey_requested_at),
        "checked_at": _iso(policy.rekey_checked_at),
        "undo_dropped_at": _iso(policy.rekey_undo_dropped_at),
        "preview": _run_view(_latest(db, policy, PREVIEW)),
        "rekey": _run_view(_latest(db, policy, REKEY)),
        "apply": _run_view(_latest(db, policy, APPLY)),
        "check": _run_view(_latest(db, policy, CHECK)),
        "drop_undo": _run_view(_latest(db, policy, DROP_UNDO)),
        "signed": backup_signing.signing_on(target),
        "offsite": bool(getattr(target, "replica_target_id", None)),
    })  # fmt: skip
    return out


class RekeyRefused(Exception):
    """The rekey step cannot be taken now; ``code`` says why."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _require_available(db: Session, policy: Optional[models.BackupPolicy]) -> None:
    why = unavailable(db, policy)
    if why is not None:
        raise RekeyRefused(why)


def _host(db: Session, policy: models.BackupPolicy) -> Optional[models.Host]:
    return db.query(models.Host).filter(models.Host.id == policy.host_id).first()


def preview(db: Session, policy: models.BackupPolicy, actor: str) -> models.BackupRun:
    """A dry run on the host: what is left to rewrap, and how old it is."""
    _require_available(db, policy)
    if _phase(db, policy) not in (IDLE, FAILED, DONE):
        raise RekeyRefused("busy")
    return jobs._queue(  # pylint: disable=protected-access
        db, policy, policy.host_id, PREVIEW, CommandType.BACKUP_RUN,
        {"policy_id": str(policy.id), "action": REKEY, "dry_run": True}, actor,
    )  # fmt: skip


def start(db: Session, policy: models.BackupPolicy, now: datetime) -> None:
    """Ask for the rekey (or ask again after a failed or partial one): the
    storage host's grant takes the rekey on the next configure, and the tick
    queues the host's run once the storage host has it."""
    _require_available(db, policy)
    if _phase(db, policy) not in (IDLE, FAILED, APPLY_FAILED, CHECK_FAILED, DONE):
        raise RekeyRefused("busy")
    policy.rekey_requested_at = now
    policy.rekey_checked_at = None
    policy.rekey_undo_dropped_at = None
    policy.config_version += 1  # the grant now allows the rekey


def drop_undo(db: Session, policy: models.BackupPolicy, actor: str) -> models.BackupRun:
    """Remove the proxy's undo journal, once the repository read back with
    the post-quantum key alone."""
    if _phase(db, policy) not in (UNDO_PENDING, DROP_FAILED):
        raise RekeyRefused("not_checked")
    if STORAGE_ABILITY not in jobs.storage_abilities(policy):
        raise RekeyRefused("storage_restate")
    target = backup_signing.target_of(db, policy)
    storage = jobs.storage_host(db, target) if target is not None else None
    host = _host(db, policy)
    if storage is None or host is None:
        raise RekeyRefused("no_storage")
    return jobs._queue(  # pylint: disable=protected-access
        db, policy, storage.id, DROP_UNDO, CommandType.BACKUP_RUN,
        {"policy_id": str(policy.id), "action": DROP_UNDO,
         "client": proxy.client_name(host)}, actor,
    )  # fmt: skip


def tick(db: Session, policy: models.BackupPolicy) -> bool:
    """Queue the host's rekey once the storage host acknowledged the grant
    that allows it; True when queued.  Never while a capture, verification
    or storage job of the repository is pending (a rekey takes the lock)."""
    if _phase(db, policy) != WAITING or unavailable(db, policy) is not None:
        return False
    if (policy.storage_acked_version or 0) < policy.config_version:
        return False  # the grant with the rekey has not reached the proxy yet
    busy = ("capture", jobs.VERIFY, CHECK, APPLY) + tuple(jobs.STORAGE_ACTIONS)
    if any(jobs.pending(db, policy.id, action) for action in busy):
        return False
    jobs._queue(  # pylint: disable=protected-access
        db, policy, policy.host_id, REKEY, CommandType.BACKUP_RUN,
        {"policy_id": str(policy.id), "action": REKEY, "needs_key": True},
        jobs.SYSTEM_ACTOR,
    )  # fmt: skip
    logger.info("Backup policy %s: rekey onto post-quantum key %s queued on host %s",
                policy.id, target_key_id(policy), policy.host_id)  # fmt: skip
    return True


def _count(result: Any, key: str) -> int:
    """A count of restate's result (0 when it is not one)."""
    value = result.get(key) if isinstance(result, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _queue_check(db: Session, policy: models.BackupPolicy) -> None:
    jobs._queue(  # pylint: disable=protected-access
        db, policy, policy.host_id, CHECK, CommandType.BACKUP_RUN,
        {"policy_id": str(policy.id), "action": jobs.VERIFY, "needs_key": True},
        jobs.SYSTEM_ACTOR,
    )  # fmt: skip


def _queue_apply(db: Session, run: models.BackupRun, policy) -> bool:
    """What the proxy staged goes in place on the storage host, as root;
    False (said on the run) when there is no storage host to ask."""
    target = backup_signing.target_of(db, policy)
    storage = jobs.storage_host(db, target) if target is not None else None
    host = _host(db, policy)
    if storage is None or host is None:
        run.status = "failed"  # type: ignore[assignment]  # classic Column attribute; a str at runtime
        run.message = _(  # type: ignore[assignment]  # classic Column attribute; a str at runtime
            "The rekey left files for the storage host to put in place, but "
            "this backup has no storage host"
        )
        logger.error("Backup policy %s: the rekey staged files and the policy has "
                     "no storage host to put them in place", policy.id)  # fmt: skip
        return False
    jobs._queue(  # pylint: disable=protected-access
        db, policy, storage.id, APPLY, CommandType.BACKUP_RUN,
        {"policy_id": str(policy.id), "action": APPLY,
         "client": proxy.client_name(host)}, jobs.SYSTEM_ACTOR,
    )  # fmt: skip
    return True


def _after_rekey(db: Session, run: models.BackupRun, policy, result) -> None:
    """A good rekey is read back with the post-quantum key alone -- after
    the storage host has put in place what the proxy staged, if anything."""
    if run.status != "ok":
        logger.error("Backup policy %s: rekey on host %s ended %s: %s",
                     policy.id, run.host_id, run.status, run.message)  # fmt: skip
        return
    staged = _count(result, "staged")
    if staged > 0:
        if _queue_apply(db, run, policy):
            logger.info("Backup policy %s: rekey staged %d files for the storage "
                        "host to put in place", policy.id, staged)  # fmt: skip
        return
    _queue_check(db, policy)


def _after_apply(db: Session, run: models.BackupRun, policy, result) -> None:
    """Everything staged is in place: read it back.  Anything else (a
    file refused or failed, the run stopped or busy) stops the flow here,
    reported with restate's counts; ``start`` again goes on from there."""
    failed = _count(result, "failed")
    stopped = isinstance(result, dict) and result.get("stopped") is True
    if run.status == "ok" and not failed and not stopped:
        logger.info("Backup policy %s: the storage host put %d rekeyed files in "
                    "place (%d already)", policy.id, _count(result, "files"),
                    _count(result, "already"))  # fmt: skip
        _queue_check(db, policy)
        return
    if run.status == "ok":
        run.status = "incomplete"  # never a silent partial apply  # type: ignore[assignment]  # classic Column attribute; a str at runtime
    logger.error(
        "Backup policy %s: the storage host's rekey apply ended %s (%d put in "
        "place, %d failed, stopped %s): %s",
        policy.id, run.status, _count(result, "files"), failed, stopped, run.message,
    )  # fmt: skip


def _after_check(_db: Session, run: models.BackupRun, policy, _result) -> None:
    if run.status != "ok":
        logger.error(
            "Backup policy %s: the rekeyed repository did not read back with the "
            "post-quantum key alone (%s: %s); its undo journal is kept",
            policy.id, run.status, run.message,
        )  # fmt: skip
        return
    policy.rekey_checked_at = jobs.now()
    policy.config_version += 1  # the rekey leaves the grant
    logger.info("Backup policy %s: rekeyed repository reads with its post-quantum "
                "key alone", policy.id)  # fmt: skip


def _after_drop(_db: Session, run: models.BackupRun, policy, result) -> None:
    removed = isinstance(result, dict) and result.get("removed") is True
    if run.status == "ok" and removed:
        policy.rekey_undo_dropped_at = jobs.now()
        logger.info("Backup policy %s: rekey undo journal removed", policy.id)
        return
    logger.error("Backup policy %s: the rekey undo journal was not removed (%s: %s)",
                 policy.id, run.status, run.message)  # fmt: skip


def _after_preview(_db: Session, run: models.BackupRun, policy, _result) -> None:
    if run.status != "ok":
        logger.warning("Backup policy %s: rekey preview ended %s: %s",
                       policy.id, run.status, run.message)  # fmt: skip


# backup_results' dispatch: what follows each run.
AFTER = {
    PREVIEW: _after_preview,
    REKEY: _after_rekey,
    APPLY: _after_apply,
    CHECK: _after_check,
    DROP_UNDO: _after_drop,
}
