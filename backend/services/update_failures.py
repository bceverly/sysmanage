# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Why a host's last update of a package failed, kept and shown.

netbsd, 2026-12-26: restate 5.5.0.2 -> 6.0.0.7 was requested from the console
several times and never applied; the reason (the agent's root helper refused
the package install for a rules section its rules file lacked) reached only
the agent's log.  The agent did send it, in ``update_apply_result``, but the
server kept it only on the execution log of a pending request and in one
worker's memory, and the agent's rescan right after replaced the "failed"
row with a fresh one -- so the Updates page showed nothing.

Now the reason is kept on the package's execution log whatever started the
update, and the update lists carry each listed package's ``last_failure``
(the newest log for that package, when it failed): the row shows why until
an update of it is requested again or succeeds.
"""

from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional, Tuple

from sqlalchemy import tuple_
from sqlalchemy.orm import Session

from backend.persistence import models

# The longest reason kept (the agent sends the tool's output tail at most).
MAX_ERROR = 4000
FAILED = "failed"

Key = Tuple[str, str, str]


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def reason_of(package: Dict[str, Any]) -> str:
    """The agent's reason for a failed package, bounded."""
    error = package.get("error") or package.get("reason") or ""
    return str(error)[:MAX_ERROR]


def record_without_request(
    db: Session, host_id: Any, package: Dict[str, Any]
) -> Optional[models.UpdateExecutionLog]:
    """A failed package with no pending request to close (an automatic or
    fleet run, a request from an older server): its own failed log, so the
    reason is kept all the same."""
    name, manager = package.get("package_name"), package.get("package_manager")
    if not (name and manager):
        return None
    listed = (
        db.query(models.PackageUpdate)
        .filter(
            models.PackageUpdate.host_id == host_id,
            models.PackageUpdate.package_name == name,
            models.PackageUpdate.package_manager == manager,
        )
        .first()
    )
    now = _now()
    log = models.UpdateExecutionLog(
        host_id=host_id,
        package_name=str(name)[:255],
        package_manager=str(manager)[:50],
        from_version=str(
            package.get("old_version")
            or (listed.current_version if listed else None)
            or "unknown"
        )[:100],
        to_version=str(
            package.get("new_version")
            or (listed.available_version if listed else None)
            or "unknown"
        )[:100],
        execution_status=FAILED,
        completed_at=now,
        error_log=reason_of(package),
        execution_method="agent",
        created_at=now,
        updated_at=now,
    )
    db.add(log)
    return log


def last_failures(db: Session, keys: Iterable[Key]) -> Dict[Key, Dict[str, Any]]:
    """``{(host id, package, manager): {"error", "at", "to_version"}}`` for each
    key whose newest execution log failed."""
    wanted = {(str(h), n, m) for h, n, m in keys if h and n and m}
    if not wanted:
        return {}
    hosts = {h for h, _n, _m in wanted}
    pairs = {(n, m) for _h, n, m in wanted}
    rows = (
        db.query(models.UpdateExecutionLog)
        .filter(
            models.UpdateExecutionLog.host_id.in_(hosts),
            tuple_(
                models.UpdateExecutionLog.package_name,
                models.UpdateExecutionLog.package_manager,
            ).in_(pairs),
        )
        .order_by(models.UpdateExecutionLog.created_at.desc())
        .all()
    )
    newest: Dict[Key, Any] = {}
    for log in rows:
        newest.setdefault(
            (str(log.host_id), log.package_name, log.package_manager), log
        )
    return {
        key: {
            "error": log.error_log or "",
            "at": (log.completed_at or log.updated_at or log.created_at).isoformat(),
            "to_version": log.to_version,
        }
        for key, log in newest.items()
        if key in wanted and log.execution_status == FAILED
    }


def failure_for(failures: Dict[Key, Dict[str, Any]], update: Any) -> Optional[dict]:
    """The ``last_failure`` of one PackageUpdate row, or None."""
    return failures.get(
        (str(update.host_id), update.package_name, update.package_manager)
    )


def keys_of(updates: Iterable[Any]) -> Iterable[Key]:
    """The (host, package, manager) keys of PackageUpdate rows."""
    return [(str(u.host_id), u.package_name, u.package_manager) for u in updates]
