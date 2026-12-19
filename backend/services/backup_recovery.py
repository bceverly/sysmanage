# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Recovery at scale: a host's backup running somewhere else (ROADMAP 27.2).

One ``backup_recovery`` row per recovery, and the steps it goes through:

* ``restore_to`` (Community, ``backup_transfer``): the storage host grants
  one restore of one snapshot; another enrolled host restores the whole
  snapshot into place as itself; it reboots and reports in.
* ``clone`` / ``migrate`` (Enterprise, ``backup_clone``): a NEW host made
  from a snapshot on a hypervisor host; a migration takes a fresh capture of
  the live host first.
* ``rebuild`` (Enterprise, ``backup_pxe``): a host's snapshot installed over
  PXE onto a machine that boots from the network.
* ``drill`` (Enterprise, ``backup_drill``): a sandbox clone, probed,
  recorded as restore evidence and destroyed.

When the new host has reported in, the SOURCE is dealt with as asked:
left, shut down (the agent's own shutdown, Community) or wiped and enrolled
again over PXE (Enterprise, held by four-eyes with the request).  Nothing is
done to the source before then, and a failed step leaves it untouched: never
two live hosts with one identity or one address.  Each module registers its
steps here (``register``); the backup tick drives them (``tick``), and the
results of their runs come back through ``after_run``.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import config_mgmt_dispatch
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

RESTORE_TO = "restore_to"
CLONE = "clone"
MIGRATE = "migrate"
REBUILD = "rebuild"
DRILL = "drill"
KINDS = (RESTORE_TO, CLONE, MIGRATE, REBUILD, DRILL)

# States.  The ones each kind goes through are its module's; these are shared.
SOURCE_STEP = "source_action"
DONE = "done"
FAILED = "failed"
CANCELED = "canceled"
FINAL = (DONE, FAILED, CANCELED)

LEAVE = "leave"
SHUTDOWN = "shutdown"
WIPE = "wipe"
SOURCE_ACTIONS = (LEAVE, SHUTDOWN, WIPE)

# A new host that has not reported in by then has failed (its builder's own
# timeouts are shorter; this only stops a recovery waiting for ever).
STEP_HOURS = 24


@dataclass(frozen=True)
class Steps:
    """What a module does with the recoveries in its states.  ``advance(db,
    rec, now)`` moves one along on a tick; ``after_run(db, rec, run,
    result)`` takes a run's result; ``cancel(db, rec)`` undoes what is
    undone when it is canceled."""

    states: tuple
    advance: Optional[Callable[..., None]] = None
    after_run: Optional[Callable[..., None]] = None
    cancel: Optional[Callable[..., None]] = None


_STEPS: List[Steps] = []
# A wipe is Enterprise (backup_pxe): it registers what it does.
_WIPE: Dict[str, Callable[..., None]] = {}


def register(steps: Steps) -> None:
    _STEPS.append(steps)


def register_wipe(start: Callable[..., None], advance: Callable[..., None]) -> None:
    _WIPE.update(start=start, advance=advance)


def _steps_for(state: str) -> Optional[Steps]:
    return next((s for s in _STEPS if state in s.states), None)


# --- the row ----------------------------------------------------------------


def create(  # pylint: disable=too-many-arguments
    db: Session,
    kind: str,
    source: models.Host,
    *,
    state: str,
    requested_by: str,
    options: Optional[Dict[str, Any]] = None,
    **fields: Any,
) -> models.BackupRecovery:
    """A new recovery of ``source``; the caller commits."""
    now = jobs.now()
    rec = models.BackupRecovery(
        kind=kind,
        state=state,
        source_host_id=source.id,
        requested_by=requested_by,
        options=json.dumps(options or {}),
        created_at=now,
        updated_at=now,
        **fields,
    )
    db.add(rec)
    db.flush()
    return rec


def options(rec: models.BackupRecovery) -> Dict[str, Any]:
    try:
        value = json.loads(rec.options) if rec.options else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def set_option(rec: models.BackupRecovery, **values: Any) -> None:
    rec.options = json.dumps({**options(rec), **values})


def move(rec: models.BackupRecovery, state: str, message: Optional[str] = None) -> None:
    """On to ``state``; a final one closes the recovery."""
    rec.state = state
    rec.updated_at = jobs.now()
    if message is not None:
        rec.message = message[:500]
    if state in FINAL:
        rec.finished_at = rec.finished_at or rec.updated_at
    detail = f" ({sanitize_log(message)})" if message else ""
    # Every caller-supplied string here goes through sanitize_log (CR/LF/TAB
    # stripped), which Sonar's taint analysis does not know as a sanitizer.
    logger.info(  # NOSONAR - values sanitized with sanitize_log above
        "Recovery %s (%s) of host %s: %s%s",
        rec.id,
        sanitize_log(rec.kind),
        rec.source_host_id,
        sanitize_log(state),
        detail,
    )


def fail(rec: models.BackupRecovery, message: str) -> None:
    move(rec, FAILED, message)


def live(db: Session) -> List[models.BackupRecovery]:
    return (
        db.query(models.BackupRecovery)
        .filter(models.BackupRecovery.state.notin_(FINAL))
        .order_by(models.BackupRecovery.created_at)
        .all()
    )


def by_run(db: Session, run_id: Any) -> Optional[models.BackupRecovery]:
    key = jobs.as_uuid(run_id)
    if key is None:
        return None
    return (
        db.query(models.BackupRecovery)
        .filter(models.BackupRecovery.run_id == key)
        .first()
    )


def overdue(
    rec: models.BackupRecovery, now: datetime, hours: float = STEP_HOURS
) -> bool:
    """Has this step waited longer than ``hours``?"""
    return now - (rec.updated_at or rec.created_at) > timedelta(hours=hours)


def reported_since(host: Optional[models.Host], since: Optional[datetime]) -> bool:
    """Has ``host`` reported in after ``since``?"""
    seen = getattr(host, "last_access", None) if host is not None else None
    return bool(seen and host.active and (since is None or seen > since))


# --- results and ticks -------------------------------------------------------


def after_run(
    db: Session, run: models.BackupRun, _policy, result: Dict[str, Any]
) -> None:
    """A run a recovery started ended (``backup_results._AFTER``)."""
    rec = by_run(db, run.id)
    if rec is None or rec.state in FINAL:
        return
    steps = _steps_for(rec.state)
    if steps is not None and steps.after_run is not None:
        steps.after_run(db, rec, run, result)
        db.flush()


def tick(db: Session, now: Optional[datetime] = None) -> None:
    """The backup tick's pass: every live recovery one step further."""
    now = now or jobs.now()
    for rec in live(db):
        try:
            _advance(db, rec, now)
            db.commit()
        except Exception:  # pylint: disable=broad-except
            db.rollback()
            logger.exception("Recovery %s could not advance", rec.id)


def _advance(db: Session, rec: models.BackupRecovery, now: datetime) -> None:
    if rec.state == SOURCE_STEP:
        source_step(db, rec, now)
        return
    steps = _steps_for(rec.state)
    if steps is not None and steps.advance is not None:
        steps.advance(db, rec, now)


def cancel(db: Session, rec: models.BackupRecovery, user: str) -> bool:
    """Stop a recovery that has not finished; False when it had."""
    if rec.state in FINAL:
        return False
    steps = _steps_for(rec.state)
    if steps is not None and steps.cancel is not None:
        steps.cancel(db, rec)
    move(rec, CANCELED, f"Canceled by {user}")
    db.commit()
    return True


# --- the source, once the new host is up --------------------------------------


def new_host_up(db: Session, rec: models.BackupRecovery) -> None:
    """The new host has reported in: on to the source's step."""
    move(rec, SOURCE_STEP)
    source_step(db, rec, jobs.now())


def source_step(db: Session, rec: models.BackupRecovery, now: datetime) -> None:
    """Leave the source, shut it down, or wipe it over PXE."""
    source = db.get(models.Host, rec.source_host_id)
    action = rec.source_action or LEAVE
    if action == LEAVE or source is None:
        move(rec, DONE)
        return
    if action == SHUTDOWN:
        if rec.source_state is None:
            config_mgmt_dispatch.queue_command(db, source.id, "shutdown_system", {})
            rec.source_state = "sent"
            logger.info("Recovery %s: shutdown sent to %s", rec.id, source.fqdn)
        move(rec, DONE)
        return
    wipe = _WIPE.get("start" if rec.source_state is None else "advance")
    if wipe is None:
        # The license lapsed while it ran: nothing is done to the source.
        rec.source_state = "skipped"
        move(rec, DONE, "The source was left as it is: wiping it needs the "
                        "Enterprise provisioning engine")  # fmt: skip
        return
    wipe(db, rec, source, now)


# --- views -------------------------------------------------------------------


def _iso(when: Optional[datetime]) -> Optional[str]:
    return when.isoformat() if when is not None else None


def _fqdn(db: Session, host_id: Any) -> Optional[str]:
    host = db.get(models.Host, host_id) if host_id else None
    return host.fqdn if host is not None else None


def _result(rec: models.BackupRecovery) -> Optional[Dict[str, Any]]:
    try:
        return json.loads(rec.result) if rec.result else None
    except ValueError:
        return None


def view(db: Session, rec: models.BackupRecovery) -> Dict[str, Any]:
    opts = options(rec)
    return {
        "id": str(rec.id),
        "kind": rec.kind,
        "state": rec.state,
        "source_host_id": str(rec.source_host_id),
        "source": _fqdn(db, rec.source_host_id),
        "target_host_id": str(rec.target_host_id) if rec.target_host_id else None,
        "target": _fqdn(db, rec.target_host_id),
        "new_host_id": str(rec.new_host_id) if rec.new_host_id else None,
        "new_host": _fqdn(db, rec.new_host_id),
        "snapshot": rec.snapshot,
        "name": rec.name,
        "source_action": rec.source_action,
        "source_state": rec.source_state,
        "message": rec.message,
        "result": _result(rec),
        "mac": opts.get("mac"),
        "keep_network": opts.get("keep_network"),
        "requested_by": rec.requested_by,
        "approved_by": rec.approved_by,
        "created_at": _iso(rec.created_at),
        "updated_at": _iso(rec.updated_at),
        "finished_at": _iso(rec.finished_at),
    }


def recent(
    db: Session, host_id: Any = None, kind: Optional[str] = None, limit: int = 50
) -> List[Dict[str, Any]]:
    """Live recoveries first, then the latest finished ones."""
    query = db.query(models.BackupRecovery)
    if host_id is not None:
        query = query.filter(models.BackupRecovery.source_host_id == host_id)
    if kind is not None:
        query = query.filter(models.BackupRecovery.kind == kind)
    rows = query.order_by(models.BackupRecovery.created_at.desc()).limit(limit).all()
    out = [view(db, rec) for rec in rows]
    out.sort(key=lambda r: (r["state"] in FINAL, ""), reverse=False)
    return out
