# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Where the Pro+ automation engine keeps its scripts, their versions, runs
and schedules (ROADMAP 28.5, Bryan's decision 2026-12-21).

The engine kept them in each server worker's memory: a script saved on one
worker was unknown on the others, a run's results updated only the worker
that processed them, a schedule fired only on the worker that held it (the
schedule loop runs on the leader alone), and all of it was lost on a
restart.  Handed to the engine as ``services.automation_records``
(``proplus_services``), this keeps them in the tenant database, so every
worker sees the same state:

* a script edit is refused when someone else changed the script since it was
  read (the version moved on: a conditional UPDATE), so two edits at once
  cannot both become version N+1;
* a run is changed under its row lock (``SELECT ... FOR UPDATE`` on
  PostgreSQL), so two workers recording two hosts' results at once both
  land;
* a schedule fires once a minute however many loops look at it (a
  conditional UPDATE claims the minute).

Records are plain dicts in the engine's own shape (ISO-8601 UTC strings for
times).  The engine masks every secret value before a record gets here and
keeps the values in OpenBAO (``automation_secrets``); ``secret_ref`` is that
path.  Which database: the active tenant's in a request or in a tenant scope
(``scopes``, for the schedule loop); a run's results by the host's tenant.
"""

import copy
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Iterator, List, Optional

from sqlalchemy.orm import sessionmaker

from backend.persistence.models import (
    AutomationExecution,
    AutomationSchedule,
    AutomationScript,
    AutomationScriptVersion,
)
from backend.persistence.partitions import (
    get_request_engine,
    iter_host_databases,
    tenant_engine_for_host,
)
from backend.persistence.tenant_context import tenant_scope

logger = logging.getLogger(__name__)

_TIMES = ("created_at", "updated_at", "requested_at", "next_run", "last_run")
_SCRIPT = (
    "id", "name", "description", "shell", "content", "parameters",
    "timeout_seconds", "requires_approval", "tags", "version", "created_by",
    "created_at", "updated_at", "secret_ref",
)  # fmt: skip
_VERSION = (
    "script_id", "version", "content", "parameters", "shell",
    "timeout_seconds", "requires_approval", "created_by", "created_at",
    "secret_ref",
)  # fmt: skip
_EXECUTION = (
    "id", "script_id", "script_version", "requested_by", "requested_at",
    "status", "parameter_values", "rendered_content", "host_results",
    "approval_id", "shell", "timeout_seconds",
)  # fmt: skip
_SCHEDULE = (
    "id", "name", "script_id", "host_ids", "parameter_values", "cron",
    "enabled", "next_run", "last_run", "last_status", "created_by",
    "created_at", "secret_ref",
)  # fmt: skip
_JSON_DEFAULTS = {
    "parameters": list,
    "tags": list,
    "host_results": list,
    "host_ids": list,
    "parameter_values": dict,
}


class Conflict(Exception):
    """The script changed since it was read."""


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _to_db_time(value) -> Optional[datetime]:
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


def _values(record: Dict[str, Any], names) -> Dict[str, Any]:
    """A record as column values."""
    values = {name: record.get(name) for name in names}
    for name in _TIMES:
        if name in values:
            values[name] = _to_db_time(values[name])
    for name, empty in _JSON_DEFAULTS.items():
        if name in values and values[name] is None:
            values[name] = empty()
    return values


def _record(row, names) -> Dict[str, Any]:
    record = {name: getattr(row, name) for name in names}
    for name in _TIMES:
        if name in record:
            record[name] = _to_iso(record[name])
    for name, empty in _JSON_DEFAULTS.items():
        if name in record:
            # A deep copy: a change to the record must never reach the
            # row's own JSON value, or the ORM sees nothing to write.
            record[name] = copy.deepcopy(empty(record[name] or empty()))
    return record


def _engine_for(host_id: Optional[str] = None):
    if host_id:
        engine = tenant_engine_for_host(str(host_id))
        if engine is not None:
            return engine
    return get_request_engine()


@contextmanager
def _session(host_id: Optional[str] = None):
    session = sessionmaker(bind=_engine_for(host_id))()
    try:
        yield session
    finally:
        session.close()


def scopes() -> Iterator[Optional[str]]:
    """Each tenant database in turn, in that tenant's scope (the schedule
    loop, which runs outside any request)."""
    for label, tenant, session in iter_host_databases():
        session.close()
        with tenant_scope(tenant):
            yield label


# --- scripts -----------------------------------------------------------------


def script_get(script_id: str) -> Optional[Dict[str, Any]]:
    with _session() as session:
        row = session.get(AutomationScript, str(script_id))
        return None if row is None else _record(row, _SCRIPT)


def script_list() -> List[Dict[str, Any]]:
    with _session() as session:
        rows = session.query(AutomationScript).order_by(AutomationScript.name).all()
        return [_record(row, _SCRIPT) for row in rows]


def script_save(
    record: Dict[str, Any],
    snapshot: Optional[Dict[str, Any]] = None,
    expected_version: Optional[int] = None,
) -> None:
    """Keep a script: a new one (``expected_version`` None), or the next
    version of one still at ``expected_version`` -- ``Conflict`` when it has
    moved on.  ``snapshot``: the version it replaces, kept in its history."""
    values = _values(record, _SCRIPT)
    with _session() as session:
        if expected_version is None:
            if session.get(AutomationScript, values["id"]) is not None:
                raise Conflict(values["id"])
            session.add(AutomationScript(**values))
        else:
            changed = (
                session.query(AutomationScript)
                .filter(
                    AutomationScript.id == values["id"],
                    AutomationScript.version == int(expected_version),
                )
                .update(
                    {k: v for k, v in values.items() if k != "id"},
                    synchronize_session=False,
                )
            )
            if changed != 1:
                session.rollback()
                raise Conflict(values["id"])
        if snapshot is not None:
            session.merge(AutomationScriptVersion(**_values(snapshot, _VERSION)))
        session.commit()


def script_delete(script_id: str) -> Optional[List[str]]:
    """Remove a script and its history; the OpenBAO paths they held (for
    the engine to delete), or None when there was no such script."""
    script_id = str(script_id)
    with _session() as session:
        row = session.get(AutomationScript, script_id)
        if row is None:
            return None
        versions = session.query(AutomationScriptVersion).filter(
            AutomationScriptVersion.script_id == script_id
        )
        refs = [row.secret_ref] + [v.secret_ref for v in versions]
        versions.delete(synchronize_session=False)
        session.delete(row)
        session.commit()
        return [ref for ref in refs if ref]


def script_versions(script_id: str) -> List[Dict[str, Any]]:
    """The earlier versions of a script (not the current one)."""
    with _session() as session:
        rows = (
            session.query(AutomationScriptVersion)
            .filter(AutomationScriptVersion.script_id == str(script_id))
            .order_by(AutomationScriptVersion.version)
            .all()
        )
        return [_record(row, _VERSION) for row in rows]


def script_version(script_id: str, version: int) -> Optional[Dict[str, Any]]:
    with _session() as session:
        row = session.get(AutomationScriptVersion, (str(script_id), int(version)))
        return None if row is None else _record(row, _VERSION)


# --- runs ----------------------------------------------------------------------


def execution_put(record: Dict[str, Any]) -> None:
    """Keep a run (a new one, or replace it)."""
    with _session() as session:
        session.merge(AutomationExecution(**_values(record, _EXECUTION)))
        session.commit()


def execution_get(execution_id: str) -> Optional[Dict[str, Any]]:
    with _session() as session:
        row = session.get(AutomationExecution, str(execution_id))
        return None if row is None else _record(row, _EXECUTION)


def execution_list(
    script_id: Optional[str] = None, status: Optional[str] = None, limit: int = 100
) -> List[Dict[str, Any]]:
    """Runs, newest first."""
    with _session() as session:
        query = session.query(AutomationExecution)
        if script_id is not None:
            query = query.filter(AutomationExecution.script_id == script_id)
        if status is not None:
            query = query.filter(AutomationExecution.status == status)
        rows = (
            query.order_by(AutomationExecution.requested_at.desc())
            .limit(max(0, int(limit)))
            .all()
        )
        return [_record(row, _EXECUTION) for row in rows]


def execution_update(
    execution_id: str,
    change: Callable[[Dict[str, Any]], Optional[Dict[str, Any]]],
    host_id: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Change a run under its row lock: ``change(record)`` returns the new
    record (None: no change).  ``host_id``: a host of the run, to find its
    tenant's database outside a request (an agent's result).  None when
    there is no such run."""
    with _session(host_id) as session:
        row = (
            session.query(AutomationExecution)
            .filter(AutomationExecution.id == str(execution_id))
            .with_for_update()
            .first()
        )
        if row is None:
            return None
        new = change(_record(row, _EXECUTION))
        if new is None:
            session.rollback()
            return _record(row, _EXECUTION)
        for name, value in _values(new, _EXECUTION).items():
            if name != "id":
                setattr(row, name, value)
        session.commit()
        return _record(row, _EXECUTION)


# --- schedules -----------------------------------------------------------------


def schedule_put(record: Dict[str, Any]) -> None:
    with _session() as session:
        session.merge(AutomationSchedule(**_values(record, _SCHEDULE)))
        session.commit()


def schedule_get(schedule_id: str) -> Optional[Dict[str, Any]]:
    with _session() as session:
        row = session.get(AutomationSchedule, str(schedule_id))
        return None if row is None else _record(row, _SCHEDULE)


def schedule_list() -> List[Dict[str, Any]]:
    with _session() as session:
        rows = session.query(AutomationSchedule).order_by(AutomationSchedule.name)
        return [_record(row, _SCHEDULE) for row in rows]


def schedule_delete(schedule_id: str) -> Optional[Dict[str, Any]]:
    """Remove a schedule; what it was (for its OpenBAO path), or None."""
    with _session() as session:
        row = session.get(AutomationSchedule, str(schedule_id))
        if row is None:
            return None
        record = _record(row, _SCHEDULE)
        session.delete(row)
        session.commit()
        return record


def schedule_claim(schedule_id: str, now=None) -> bool:
    """Claim this minute's run of a schedule: True for exactly one caller
    per minute, however many look at it at once."""
    now = _to_db_time(now) or _now()
    minute = now.replace(second=0, microsecond=0)
    with _session() as session:
        changed = (
            session.query(AutomationSchedule)
            .filter(
                AutomationSchedule.id == str(schedule_id),
                (AutomationSchedule.last_run.is_(None))
                | (AutomationSchedule.last_run < minute),
            )
            .update({"last_run": now}, synchronize_session=False)
        )
        session.commit()
        return changed == 1


def schedule_mark(schedule_id: str, status: str, now=None) -> None:
    """Record how a schedule's run went."""
    with _session() as session:
        values = {"last_status": status}
        if now is not None:
            values["last_run"] = _to_db_time(now)
        session.query(AutomationSchedule).filter(
            AutomationSchedule.id == str(schedule_id)
        ).update(values, synchronize_session=False)
        session.commit()
