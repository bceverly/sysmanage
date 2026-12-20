# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The facts the off-site copy's rolling fulls are planned from (2026-12-20).

The plan itself -- which datasets get a full tonight, in what order, and
the estimates the Cloud copy card shows -- is the Professional+ engine's
(``backup_engine.offsite_rolling_plan`` / ``offsite_rolling_estimate``).
This module gathers what the engine needs, from the record here:

* per dataset in the bucket: its newest restore point and whether its
  chain is complete, its newest full and when it started, its key, and
  whether this year already has its yearly full;
* the datasets the copy takes as the storage host last listed them, with
  what a compressed full of each carries and how far a full in progress
  got;
* the measured upload rate (past uploads' bytes and seconds), the night's
  window (the copy's hour in the storage host's own time zone, until
  business-hours caps begin), and the incrementals' bytes per day.

The newest restore point is the newest SNAPSHOT (their names sort by time),
not the newest upload: a full that took several nights lands after the
incrementals of those nights, which build on its snapshot.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_offsite as offsite

logger = logging.getLogger(__name__)

RATE_DAYS = 60
INCREMENTAL_DAYS = 14


def rolling_engine():
    """backup_engine when it plans rolling fulls; None for an older engine
    (it plans the old way) or none at all."""
    module = offsite.engine()
    return (
        module
        if module is not None and hasattr(module, "offsite_rolling_plan")
        else None
    )


def _chain_ok(by_snapshot: Dict[str, Any], snapshot: str) -> Tuple[bool, Optional[Any]]:
    """(complete, its full) for the restore point ``snapshot``: walking the
    bases back to a full, all under one key."""
    current, keys = by_snapshot.get(snapshot), set()
    while current is not None:
        keys.add(current.key_id)
        if current.kind == "full":
            return len(keys) == 1, current
        current = by_snapshot.get(current.base_snapshot)
    return False, None


def _yearly_full(row, yearly_days: Optional[int], year_start: datetime) -> bool:
    return (
        row.kind == "full" and yearly_days is not None
        and row.retention_days == yearly_days and row.created_at >= year_start
    )  # fmt: skip


def seen(db: Session, copy: models.BackupOffsiteCopy, at: datetime,
         yearly_days: Optional[int] = None) -> Dict[str, Dict[str, Any]]:  # fmt: skip
    """Per dataset in the bucket: ``last_snapshot`` (the newest restore
    point), ``chain_ok``, ``last_full_at`` (when the full it builds on
    STARTED -- its expiry is counted from then), ``key_id`` and
    ``yearly_done``."""
    grouped: Dict[str, List[Any]] = {}
    for row in offsite.streams(db, copy.id):
        grouped.setdefault(row.dataset, []).append(row)
    year_start = datetime(at.year, 1, 1)
    found: Dict[str, Dict[str, Any]] = {}
    for dataset, rows in grouped.items():
        by_snapshot = offsite.by_snapshot(rows)
        newest = max(by_snapshot)
        ok, full = _chain_ok(by_snapshot, newest)
        found[dataset] = {
            "last_snapshot": newest, "chain_ok": ok,
            "key_id": by_snapshot[newest].key_id,
            "last_full_at": full.created_at if full is not None else None,
            "full_days": full.retention_days if full is not None else None,
            "yearly_done": any(_yearly_full(r, yearly_days, year_start) for r in rows),
        }  # fmt: skip
    return found


def wanted(db: Session, copy: models.BackupOffsiteCopy) -> Dict[str, Dict[str, Any]]:
    """The datasets the copy takes, as the storage host last listed them:
    ``bytes`` (a compressed full), ``bytes_sent`` and ``in_progress``."""
    listed = offsite.host_datasets(db, copy) or {}
    found = {}
    for row in listed.get("datasets") or []:
        if not row.get("in_copy"):
            continue
        going = row.get("full_in_progress") or None
        found[row["name"]] = {
            "bytes": int(row.get("compressed_bytes") or row.get("send_bytes") or 0),
            "bytes_sent": int((going or {}).get("bytes_sent") or 0),
            "in_progress": going is not None,
        }
    return found


def measured_rate(db: Session, copy: models.BackupOffsiteCopy, at: datetime):
    """Bytes per second over the uploads of the last 60 days (the engine
    takes the median of those that moved a gigabyte); None when none did."""
    rows = (
        db.query(models.BackupOffsiteRun)
        .filter(models.BackupOffsiteRun.copy_id == copy.id,
                models.BackupOffsiteRun.action == offsite.UPLOAD,
                models.BackupOffsiteRun.status.in_((offsite.OK, offsite.PARTIAL)),
                models.BackupOffsiteRun.finished_at >= at - timedelta(days=RATE_DAYS))  # fmt: skip
        .all()
    )
    runs = []
    for run in rows:
        began = run.started_at or run.queued_at
        if run.finished_at and began and run.bytes_moved:
            runs.append(
                (int(run.bytes_moved), (run.finished_at - began).total_seconds())
            )
    module = rolling_engine()
    return module.offsite_measured_rate(runs) if module is not None else None


def incremental_per_day(
    db: Session, copy: models.BackupOffsiteCopy, at: datetime
) -> int:
    since = at - timedelta(days=INCREMENTAL_DAYS)
    total = sum(
        int(r.bytes_stored or 0) for r in offsite.streams(db, copy.id)
        if r.kind == "incremental" and r.uploaded_at >= since
    )  # fmt: skip
    return total // INCREMENTAL_DAYS


def _zone(db: Session, copy: models.BackupOffsiteCopy):
    try:
        _target, host = offsite.target_and_host(db, copy.target_id)
        return ZoneInfo(host.timezone) if host.timezone else timezone.utc
    except (offsite.OffsiteRefused, ZoneInfoNotFoundError, ValueError):
        return timezone.utc


GAP_MINUTES = 60


def _local(db: Session, copy: models.BackupOffsiteCopy, moment: datetime) -> datetime:
    """Naive UTC -> the storage host's own time (its bandwidth rules are in
    it), from the time zone its agent reported; UTC when unknown."""
    zone = _zone(db, copy)
    return moment.replace(tzinfo=timezone.utc).astimezone(zone).replace(tzinfo=None)


def _limit(module, settings: Dict[str, Any], start: datetime) -> int:
    """At most until an hour before the copy's next scheduled run."""
    following = module.offsite_next_run(settings, start)
    return max(0, int((following - start).total_seconds() // 60) - GAP_MINUTES)


def window_minutes(db: Session, copy: models.BackupOffsiteCopy, settings: Dict[str, Any],
                   start: datetime) -> int:  # fmt: skip
    """The window for fulls of a run starting at ``start`` (naive UTC): until
    a tighter cap begins, at most until an hour before the next run."""
    module = rolling_engine()
    return module.offsite_window_minutes(
        settings, _local(db, copy, start), _limit(module, settings, start)
    )


def auto_interval(db: Session, copy: models.BackupOffsiteCopy, settings: Dict[str, Any],
                  facts: Dict[str, Any], churn: int) -> Dict[str, Any]:  # fmt: skip
    """The automatic 30/60/90-day band from the size, the measured rate, the
    week's shortest night at the copy's own hour and the churn (the engine's
    offsite_auto_interval says the rule)."""
    module = rolling_engine()
    start = module.offsite_next_run(settings, facts["now"])
    total = sum(item["bytes"] for item in facts["wanted"].values())
    return module.offsite_auto_interval(
        settings,
        total,
        facts["rate_bps"],
        churn,
        _local(db, copy, start),
        _limit(module, settings, start),
    )


def _facts(db: Session, copy: models.BackupOffsiteCopy, key_id: Optional[str],
           at: datetime, start: Optional[datetime] = None) -> Optional[Dict[str, Any]]:  # fmt: skip
    """``start``: when the run starts (now for a run being queued; the
    copy's next hour for the card's estimate).  Also sets the automatic
    interval into the settings (``auto_full_days``) and returns it as
    ``auto``."""
    module = rolling_engine()
    if module is None:
        return None
    settings = dict(module.offsite_settings(offsite.settings_of(copy)))
    if start is None:
        start = module.offsite_next_run(settings, at)
    days = module.offsite_retention(settings, copy.storage_class)
    facts = {
        "settings": settings, "storage_class": copy.storage_class, "key_id": key_id,
        "datasets": seen(db, copy, at, days["yearly"]), "wanted": wanted(db, copy),
        "now": at, "rate_bps": measured_rate(db, copy, at),
        "window_minutes": window_minutes(db, copy, settings, start),
    }  # fmt: skip
    churn = incremental_per_day(db, copy, at)
    auto = auto_interval(db, copy, settings, facts, churn)
    settings["auto_full_days"] = auto["days"]
    return dict(facts, auto=auto, churn=churn)


def plan(db: Session, copy: models.BackupOffsiteCopy, key_id: str,
         at: datetime) -> Optional[Dict[str, Any]]:  # fmt: skip
    """The engine's rolling plan for one upload, or None for an older
    engine (the caller plans the old way)."""
    facts = _facts(db, copy, key_id, at, start=at)
    if facts is None:
        return None
    facts.pop("auto")
    facts.pop("churn")
    return rolling_engine().offsite_rolling_plan(**facts)


def estimate(db: Session, copy: models.BackupOffsiteCopy,
             at: Optional[datetime] = None) -> Optional[Dict[str, Any]]:  # fmt: skip
    """What the Cloud copy card shows: rate, nights, hours, cost (Pro+)."""
    # pylint: disable-next=import-outside-toplevel
    from backend.services import backup_offsite_secrets as secrets  # noqa: PLC0415

    at = at or offsite.now()
    current = secrets.current_key(db, copy.id)
    try:
        facts = _facts(db, copy, current.key_id if current else None, at)
        if facts is None:
            return None
        auto = facts.pop("auto")
        churn = facts.pop("churn")
        found = rolling_engine().offsite_rolling_estimate(
            incremental_per_day=churn, **facts
        )
        return dict(found, auto=auto)
    except (ValueError, TypeError) as error:  # shown as missing, never a 500
        logger.warning("off-site copy %s: no estimate: %s", copy.id, error)
        return None
