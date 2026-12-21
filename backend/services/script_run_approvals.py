# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Where the Pro+ automation engine keeps its script-run approvals (ROADMAP
28.5, Bryan's decision 2026-12-18).

The engine kept them in memory, in each server worker separately, so an
approval made on one worker was invisible to the others and every pending
one was lost on a restart.  Handed to the engine as
``services.script_approvals`` (``proplus_services``), this keeps them in
``script_run_approval``: every worker sees the same approvals, they survive a
restart, and ``decide`` locks the row (``SELECT ... FOR UPDATE`` on
PostgreSQL) and changes it only while it is still pending (a conditional
UPDATE, which also serializes SQLite), so of two approvers deciding at once
exactly one decides and the other is told it is decided.

Records are plain dicts in the engine's own shape (ISO-8601 UTC strings for
times).  The engine owns the rules -- who may approve, what an approval
needs to send the run -- and passes them in as ``check(record)``, which
raises to refuse.

Which database: the active tenant's in a request; outside one (the
engine's scheduler) the tenant of the run's first host, else the default.
"""

import logging
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional

from sqlalchemy.orm import sessionmaker

from backend.persistence.models import ScriptRunApproval
from backend.persistence.partitions import get_request_engine, tenant_engine_for_host

logger = logging.getLogger(__name__)

PENDING = "pending"
EXPIRED = "expired"
_TIMES = ("requested_at", "expires_at", "decided_at")
_DECIDED = ("status", "approver", "rejection_reason")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _to_db_time(value) -> Optional[datetime]:
    """A naive UTC datetime from an ISO string or a datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _to_iso(value: Optional[datetime]) -> Optional[str]:
    if value is None:
        return None
    return value.replace(tzinfo=timezone.utc, microsecond=0).isoformat()


def _engine_for(host_ids: Iterable = ()):
    """The database for a run on ``host_ids``: the active tenant's in a
    request; outside one, the tenant of the first host bound to one."""
    for host_id in host_ids or ():
        engine = tenant_engine_for_host(str(host_id))
        if engine is not None:
            return engine
    return get_request_engine()


def _session(host_ids: Iterable = ()):
    return sessionmaker(bind=_engine_for(host_ids))()


_COLUMNS = (
    "id",
    "execution_id",
    "script_id",
    "script_name",
    "script_version",
    "requested_by",
    "requesters",
    "requested_at",
    "expires_at",
    "host_ids",
    "parameter_values",
    "rendered_content",
    "shell",
    "timeout_seconds",
    "status",
    "approver",
    "decided_at",
    "rejection_reason",
    # OpenBAO path of what sends a held run with a secret parameter
    # (automation_secrets, 2026-12-21).
    "secret_ref",
)


def _record(row: ScriptRunApproval) -> Dict[str, Any]:
    record = {name: getattr(row, name) for name in _COLUMNS}
    for name in _TIMES:
        record[name] = _to_iso(record[name])
    record["host_ids"] = list(record["host_ids"] or [])
    record["requesters"] = list(record["requesters"] or [])
    record["parameter_values"] = dict(record["parameter_values"] or {})
    return record


def put(record: Dict[str, Any]) -> None:
    """Keep a new pending approval."""
    values = {name: record.get(name) for name in _COLUMNS}
    for name in _TIMES:
        values[name] = _to_db_time(values[name])
    values["requested_at"] = values["requested_at"] or _now()
    if values["expires_at"] is None:
        raise ValueError("a script-run approval needs expires_at")
    values["status"] = values["status"] or PENDING
    values["requesters"] = list(values["requesters"] or [])
    values["host_ids"] = [str(h) for h in values["host_ids"] or []]
    values["parameter_values"] = dict(values["parameter_values"] or {})
    with _session(values["host_ids"]) as session:
        session.add(ScriptRunApproval(**values))
        session.commit()


def get(approval_id: str) -> Optional[Dict[str, Any]]:
    with _session() as session:
        row = session.get(ScriptRunApproval, str(approval_id))
        return None if row is None else _record(row)


def list_records(status: Optional[str] = PENDING, limit: int = 100) -> List[Dict]:
    """Approvals, newest first, optionally of one status."""
    with _session() as session:
        query = session.query(ScriptRunApproval)
        if status is not None:
            query = query.filter(ScriptRunApproval.status == status)
        rows = (
            query.order_by(ScriptRunApproval.requested_at.desc())
            .limit(max(0, int(limit)))
            .all()
        )
        return [_record(row) for row in rows]


def _set_if_pending(session, approval_id: str, values: Dict[str, Any]) -> bool:
    """Change the approval only while it is pending; True when it changed."""
    changed = (
        session.query(ScriptRunApproval)
        .filter(
            ScriptRunApproval.id == approval_id,
            ScriptRunApproval.status == PENDING,
        )
        .update(values, synchronize_session=False)
    )
    return changed == 1


def expire_due(now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Expire the pending approvals past their time; the ones expired now."""
    now = _to_db_time(now) or _now()
    expired = []
    with _session() as session:
        due = [
            row.id
            for row in session.query(ScriptRunApproval.id).filter(
                ScriptRunApproval.status == PENDING,
                ScriptRunApproval.expires_at <= now,
            )
        ]
        for approval_id in due:
            if _set_if_pending(
                session, approval_id, {"status": EXPIRED, "decided_at": now}
            ):
                expired.append(approval_id)
        session.commit()
        rows = (
            session.query(ScriptRunApproval)
            .filter(ScriptRunApproval.id.in_(expired))
            .all()
            if expired
            else []
        )
        return [_record(row) for row in rows]


def forget_secret(approval_id: str) -> None:
    """The run's secret was deleted from OpenBAO: drop its path."""
    with _session() as session:
        session.query(ScriptRunApproval).filter(
            ScriptRunApproval.id == str(approval_id)
        ).update({"secret_ref": None}, synchronize_session=False)
        session.commit()


def _locked(session, approval_id: str):
    return (
        session.query(ScriptRunApproval)
        .filter(ScriptRunApproval.id == approval_id)
        .with_for_update()
        .first()
    )


def decide(
    approval_id: str,
    check: Callable[[Dict[str, Any]], None],
    changes: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    """Decide a pending approval under its row lock.

    ``check(record)`` raises to refuse (already decided, the requester
    approving their own run, ...); ``changes`` (status, approver,
    rejection_reason) are written only while the approval is still pending.
    An approval past its time is expired first, so ``check`` sees it
    expired.  None when there is no such approval."""
    approval_id = str(approval_id)
    values = {k: v for k, v in changes.items() if k in _DECIDED}
    with _session() as session:
        row = _locked(session, approval_id)
        if row is None:
            return None
        now = _now()
        if row.status == PENDING and row.expires_at <= now:
            _set_if_pending(
                session, approval_id, {"status": EXPIRED, "decided_at": now}
            )
            session.commit()
            row = _locked(session, approval_id)
        check(_record(row))
        values["decided_at"] = now
        if not _set_if_pending(session, approval_id, values):
            # Decided by someone else since the read (SQLite has no row
            # lock): show the check what it is now; it refuses.
            session.rollback()
            session.expire_all()
            check(_record(_locked(session, approval_id)))
            logger.warning(
                "Script-run approval %s changed while it was decided; refused",
                approval_id,
            )
            raise RuntimeError("script-run approval changed while it was decided")
        session.commit()
        return _record(session.get(ScriptRunApproval, approval_id))
