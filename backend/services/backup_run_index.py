# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The newest backup run of an action, and an index that answers it from one
query while a read-only view is built.

The backups summary asked ``latest_run`` about 165 times for 15 hosts (one
query each), which made the dashboard slow on a busy server (prod,
2026-12-21).  Inside ``run_index(db)`` the newest run of every
(policy, action, status) is loaded once and each ``latest_run`` is answered
from it.  Use it only around code that does not add or change runs.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.persistence import models

_Index = Dict[Tuple[str, str], List[models.BackupRun]]
_ACTIVE: ContextVar[Optional[Tuple[Session, _Index]]] = ContextVar(
    "backup_run_index", default=None
)


def _newest_runs(db: Session) -> _Index:
    """The newest run of each (policy, action, status), by (policy, action)."""
    run = models.BackupRun
    ranked = db.query(
        run.id.label("id"),
        func.row_number()
        .over(
            partition_by=(run.policy_id, run.action, run.status),
            order_by=run.queued_at.desc(),
        )
        .label("rank"),
    ).subquery()
    index: _Index = {}
    for found in (
        db.query(run).join(ranked, ranked.c.id == run.id).filter(ranked.c.rank == 1)
    ):
        index.setdefault((str(found.policy_id), found.action), []).append(found)
    return index


@contextmanager
def run_index(db: Session):
    """Answer ``latest_run`` on ``db`` from one query until the block ends."""
    token = _ACTIVE.set((db, _newest_runs(db)))
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def latest_run(
    db: Session, policy_id: Any, action: str, statuses=None
) -> Optional[models.BackupRun]:
    """The newest run of ``action`` for ``policy_id`` (with a status in
    ``statuses``, when given)."""
    active = _ACTIVE.get()
    if active is not None and active[0] is db:
        runs = [
            found
            for found in active[1].get((str(policy_id), action), [])
            if not statuses or found.status in statuses
        ]
        return max(runs, key=lambda found: found.queued_at, default=None)
    query = db.query(models.BackupRun).filter(
        models.BackupRun.policy_id == policy_id, models.BackupRun.action == action
    )
    if statuses:
        query = query.filter(models.BackupRun.status.in_(statuses))
    return query.order_by(models.BackupRun.queued_at.desc()).first()
