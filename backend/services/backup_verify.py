# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Scheduled verification (ROADMAP 24.6, Pro+ backup_engine).

restate's ``check --read-all`` on its own cadence: a periodic test restore
that writes nothing.  It runs on the backed-up HOST, not the storage host --
an encrypted repository can only be read with its secret keys, the storage
host has never held one, and the host already receives keys for one job at
a time (24.6 S4).  It reads every pack through the host's mount, so each pass
costs the repository's size in NFS traffic (restate, 2026-10-28): hence a
cadence in days, never while a capture of that host is queued or running,
and a day's wait after a failed pass -- but half an hour after a pass its
host's restart cut short (``interrupted``, 2026-12-20), which is no failure.

Passes that fall due together are kept apart (ROADMAP 28.20; production
2026-12-05: five started at once while another host captured 498 GB to the
same NAS, and each crawled at about 0.3 MB/s for days):

* at most ``max_concurrent_verify`` (a target setting, default 1) run at once
  per STORAGE host, counted across every target on it -- the rest wait their
  turn and show as "waiting";
* a repository never verified starts its first pass a fixed delay after its
  first good capture, by host (a hash, so a restart does not bunch them
  again), spread over the cadence or a week, whichever is shorter.  After
  that each pass is due a cadence after the last, so they stay apart.

Setting the cadence needs the Pro+ backup engine; without the engine nothing
is queued (nothing could release the keys) and a repository whose last good
pass is older than its cadence shows "unverified".
"""

import hashlib
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_jobs as jobs

logger = logging.getLogger(__name__)

VERIFY = jobs.VERIFY
# The dialog's suggestion when an operator turns it on (a full read of the
# repository each time); 0 / NULL = off.
DEFAULT_INTERVAL_DAYS = 30
MAX_INTERVAL_DAYS = 365
FAILED_RETRY = timedelta(hours=24)
# Refused because the storage host was pruning or checking the repository
# (production, mail.archive, 2026-10-29: right after its first capture):
# nothing failed, so try again soon, as the storage-side jobs do.
BUSY_RETRY = timedelta(minutes=30)
GOOD = ("ok",)
# A never-verified repository's first pass is spread over at most this.
SPREAD_MAX_HOURS = 7 * 24

OFF, VERIFIED, UNVERIFIED, FAILED, RUNNING, WAITING, INTERRUPTED = (
    "off",
    "verified",
    "unverified",
    "failed",
    "running",
    "waiting",  # due or queued, but not started: its turn on the storage host
    "interrupted",  # its host restarted under it: retried at ``retry_at``
)


def _engine():
    # pylint: disable=import-outside-toplevel
    from backend.licensing.module_loader import module_loader  # noqa: PLC0415

    return module_loader.get_module("backup_engine")


def interval(policy: models.BackupPolicy) -> int:
    return int(getattr(policy, "verify_interval_days", None) or 0)


def _ended(run: Optional[models.BackupRun]) -> Optional[datetime]:
    return (run.finished_at or run.queued_at) if run is not None else None


def _since(policy: models.BackupPolicy) -> Optional[datetime]:
    """When reading the repository last changed: encryption turned on (a new
    ``-enc`` repository) or its key rotated.  A pass before then read
    something else -- production, 2026-11-03: mail.archive and nextcloud
    showed "verified" from October passes over their old unencrypted
    repositories, and would not have been read again for weeks."""
    marks = [
        getattr(policy, name, None) for name in ("encrypted_at", "encrypt_rotated_at")
    ]
    marks = [mark for mark in marks if mark is not None]
    return max(marks) if marks else None


def first_pass_delay(policy: models.BackupPolicy, days: int) -> timedelta:
    """How long after its first good capture a never-verified repository's
    first pass waits: fixed per host, spread over min(cadence, a week)."""
    span = max(1, min(days * 24, SPREAD_MAX_HOURS))
    key = str(getattr(policy, "host_id", None) or policy.id).encode("utf-8")
    digest = hashlib.sha256(key).digest()
    return timedelta(hours=int.from_bytes(digest[:8], "big") % span)


def _first_pass_anchor(db: Session, policy: models.BackupPolicy) -> Optional[datetime]:
    """Since when a never-verified repository could have been verified: its
    first good capture, or the last change to what reading it means
    (encryption turned on, key rotated), whichever is later."""
    first = (
        db.query(models.BackupRun)
        .filter(
            models.BackupRun.policy_id == policy.id,
            models.BackupRun.action == "capture",
            models.BackupRun.status.in_(jobs.GOOD_CAPTURE),
        )
        .order_by(models.BackupRun.queued_at.asc())
        .first()
    )
    if first is None:
        return None
    since = _since(policy)
    return max(_ended(first), since) if since is not None else _ended(first)


def storage_full(db: Session, policy: models.BackupPolicy) -> bool:
    """The policy's storage host already runs as many verifications as its
    target allows (counted across every target on that storage host)."""
    target = (
        db.query(models.BackupTarget)
        .filter(models.BackupTarget.id == policy.target_id)
        .first()
    )
    if target is None:
        return False
    limit = max(1, int(getattr(target, "max_concurrent_verify", None) or 1))
    target_ids = [target.id]
    if target.storage_host_id is not None:
        target_ids = [
            row.id
            for row in db.query(models.BackupTarget.id).filter(
                models.BackupTarget.storage_host_id == target.storage_host_id
            )
        ]
    running = (
        db.query(models.BackupRun.id)
        .join(models.BackupPolicy, models.BackupRun.policy_id == models.BackupPolicy.id)
        .filter(
            models.BackupPolicy.target_id.in_(target_ids),
            models.BackupRun.action == VERIFY,
            models.BackupRun.status.in_(jobs.PENDING),
        )
        .count()
    )
    return running >= limit


def last_good(db: Session, policy: models.BackupPolicy) -> Optional[models.BackupRun]:
    """The latest good pass over the repository as it is now, or None."""
    good = jobs.latest_run(db, policy.id, VERIFY, statuses=GOOD)
    since = _since(policy)
    if good is not None and since is not None and _ended(good) < since:
        return None
    return good


def _state_word(db: Session, policy, now: datetime, latest, good) -> str:
    """Which of the states above the repository is in."""
    days = interval(policy)
    status = latest.status if latest is not None else None
    if not days:
        return OFF
    if status == jobs.QUEUED:
        return WAITING  # sent, not started by the host yet
    if status in jobs.PENDING:
        return RUNNING
    if due(db, policy, now) and storage_full(db, policy):
        return WAITING  # due, behind another pass on the storage host
    if status == jobs.INTERRUPTED:
        # Not a failure: a restart cut it short (macbookair, 2026-12-19).
        return INTERRUPTED
    if latest is not None and status not in GOOD:
        return FAILED
    if good is not None and _ended(good) + timedelta(days=days) > now:
        return VERIFIED
    return UNVERIFIED


def state(db: Session, policy: models.BackupPolicy, now: datetime) -> Dict[str, Any]:
    """The repository's verification state for the UI and alerts."""
    days = interval(policy)
    latest = jobs.latest_run(db, policy.id, VERIFY)
    good = last_good(db, policy)
    out: Dict[str, Any] = {
        "interval_days": days,
        "last_good_at": _iso(_ended(good)),
        "last_status": latest.status if latest is not None else None,
        "last_at": _iso(_ended(latest)),
        "last_message": latest.message if latest is not None else None,
    }
    out["state"] = _state_word(db, policy, now, latest, good)
    if out["state"] == INTERRUPTED:
        out["retry_at"] = _iso(_ended(latest) + BUSY_RETRY)
    return out


def _iso(when: Optional[datetime]) -> Optional[str]:
    return when.isoformat() if when is not None else None


def due(db: Session, policy: models.BackupPolicy, now: datetime) -> bool:
    """A pass is due: a cadence is set, the engine is loaded, the repository
    holds a good capture, nothing that would collide is pending, the last
    pass is older than the cadence, and a failed one was not moments ago."""
    days = interval(policy)
    if not days or _engine() is None:
        return False
    if jobs.latest_run(db, policy.id, "capture", statuses=jobs.GOOD_CAPTURE) is None:
        return False
    if jobs.pending(db, policy.id, VERIFY) or jobs.pending(db, policy.id, "capture"):
        return False
    # Nor under a storage job: a prune or repack removes packs mid-read.
    if any(jobs.pending(db, policy.id, a) for a in jobs.STORAGE_ACTIONS):
        return False
    latest = jobs.latest_run(db, policy.id, VERIFY)
    if latest is not None and latest.status not in GOOD:
        wait = BUSY_RETRY if latest.status in jobs.RETRY_SOON else FAILED_RETRY
        if _ended(latest) + wait > now:
            return False
    good = last_good(db, policy)
    if good is None:
        anchor = _first_pass_anchor(db, policy)
        return anchor is not None and (anchor + first_pass_delay(policy, days) <= now)
    return _ended(good) + timedelta(days=days) <= now


def maybe_verify(
    db: Session, policy: models.BackupPolicy, host: models.Host, now: datetime
) -> bool:
    """Queue a pass when due and the host can run it; True when queued."""
    if not due(db, policy, now):
        return False
    abilities = jobs.abilities(policy)
    if "verify" not in abilities:
        logger.debug(
            "Backup policy %s: verification due, but host %s's restate cannot "
            "run a check job yet",
            policy.id,
            host.id,
        )
        return False
    needs_key = jobs.needs_secret_key(jobs.CURRENT, policy)
    if needs_key and jobs.escrow_keyed(policy):
        # Only the operator holds the key (the server's own backup, 25.9):
        # the weekly metadata check still runs; a full read cannot -- but a
        # tenant's own key is read on its key host (28.5) when it has one.
        return _on_key_host(db, policy)
    if needs_key and "decrypt" not in abilities:
        logger.debug(
            "Backup policy %s: verification due, but host %s's restate cannot "
            "take a key yet",
            policy.id,
            host.id,
        )
        return False
    if storage_full(db, policy):
        logger.debug(
            "Backup policy %s: verification due, waiting for another pass on "
            "its storage host to finish",
            policy.id,
        )
        return False
    jobs.queue_verify(db, policy, host.id, needs_key=needs_key)
    return True


def _on_key_host(db: Session, policy: models.BackupPolicy) -> bool:
    """The full read of a repository on the tenant's own key, on its key
    host; False (logged) when there is none ready."""
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_key_host as key_host  # noqa: PLC0415
    from backend.services import backup_key_host_ops as ops  # noqa: PLC0415

    if not key_host.routes(policy, jobs.CURRENT):
        return False
    try:
        ops.verify(db, policy)
    except key_host.KeyHostRefused as refused:
        logger.debug("Backup policy %s: verification due, but not on the key host: "
                     "%s", policy.id, refused.code)  # fmt: skip
        return False
    return True
