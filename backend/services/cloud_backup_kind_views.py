# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""What the Backups page shows for Drive, Contacts, Calendars and Notes
(ROADMAP 27.5).  Never a secret: an account says only whether its
app-specific password is set and when, a Drive line when its sign-in ends.
"""

from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import cloud_backup_jobs as cloud
from backend.services import cloud_backup_kind_tick as kind_tick
from backend.services import cloud_backup_kinds as kinds
from backend.services.agent_capability_service import get_capability_report

# The storage host's tools, by the command each kind is sent.
STORAGE_TOOLS = {
    kinds.DRIVE: "cloud_drive_run",
    "dav": "cloud_dav_run",
    kinds.NOTES: "cloud_notes_run",
}
NOTES_COMMAND = "cloud_notes_export"
# The agent's capability group of each (sysmanage-agent core/capabilities.py).
GROUPS = {
    "cloud_drive_run": "cloud_drive",
    "cloud_dav_run": "cloud_dav",
    "cloud_notes_run": "cloud_notes_icloud",
    NOTES_COMMAND: "cloud_notes",
}


def _iso(value) -> Optional[str]:
    return value.isoformat() if value is not None else None


def _current(db: Session, row: models.CloudBackupKind):
    return (
        db.query(models.CloudBackupRun)
        .filter(
            models.CloudBackupRun.account_id == row.account_id,
            models.CloudBackupRun.kind == row.kind,
            models.CloudBackupRun.status.in_(cloud.PENDING),
        )
        .order_by(models.CloudBackupRun.queued_at.desc())
        .first()
    )


def _last(db: Session, row: models.CloudBackupKind):
    return (
        db.query(models.CloudBackupRun)
        .filter(
            models.CloudBackupRun.account_id == row.account_id,
            models.CloudBackupRun.kind == row.kind,
            models.CloudBackupRun.status.in_(cloud.FINAL),
        )
        .order_by(models.CloudBackupRun.queued_at.desc())
        .first()
    )


def status_of(row: models.CloudBackupKind, current, retry_at, now) -> str:
    """The one word the page shows for a kind: as Photos' words, and a Drive
    sign-in about to run out reads "Needs sign-in" before it does."""
    if current is not None:
        return (
            cloud.WAITING_CODE
            if current.status == cloud.WAITING_CODE
            else (cloud.RUNNING)
        )
    if row.state == cloud.STATE_NEEDS_SIGN_IN:
        return cloud.NEEDS_SIGN_IN
    if row.kind == kinds.DRIVE and row.session_created_at is None:
        return cloud.STATE_NEW
    if kinds.drive_expiring(row, now):
        return cloud.NEEDS_SIGN_IN
    if retry_at is not None:
        return "cooling_down"
    return row.state


def _host_name(db: Session, host_id) -> Optional[str]:
    if host_id is None:
        return None
    host = db.query(models.Host).filter(models.Host.id == host_id).first()
    return host.fqdn if host is not None else None


def kind_dict(
    db: Session, account: models.CloudBackupAccount, row: models.CloudBackupKind
) -> Dict[str, Any]:
    # pylint: disable=import-outside-toplevel
    from backend.services.cloud_backup_views import run_dict  # noqa: PLC0415

    now = cloud.now()
    current = _current(db, row)
    last = _last(db, row)
    retry_at = kind_tick.apple_retry_at(db, row) if current is None else None
    return {
        "kind": row.kind,
        "enabled": bool(row.enabled),
        "interval_hours": row.interval_hours,
        "window_start_hour": row.window_start_hour,
        "status": status_of(row, current, retry_at, now),
        "ready": kind_tick.ready(account, row),
        "retry_at": _iso(retry_at),
        "state_message": row.state_message,
        "session_created_at": _iso(row.session_created_at),
        "session_expires_at": _iso(kinds.drive_expires_at(row)),
        "session_expiring": kinds.drive_expiring(row, now),
        "directory": kinds.directory_of(row),
        "notes_source": kinds.notes_source(row),
        "export_host_id": str(row.export_host_id) if row.export_host_id else None,
        "export_host": _host_name(db, row.export_host_id),
        "last_good_at": _iso(row.last_good_at),
        "items_local": row.items_local,
        "bytes_local": row.bytes_local,
        "details": cloud.parse_json(row.details) or {},
        "run_requested": row.run_requested_at is not None,
        "current_run": run_dict(current) if current is not None else None,
        "last_run": run_dict(last) if last is not None else None,
    }


def kinds_dict(db: Session, account: models.CloudBackupAccount) -> Dict[str, Any]:
    """Every kind, ``None`` for one that is off."""
    rows = kinds.kinds_of(db, account.id)
    return {
        kind: kind_dict(db, account, rows[kind]) if kind in rows else None
        for kind in kinds.KINDS
    }


def _reason(report: Optional[Dict[str, Any]], command: str) -> Dict[str, Any]:
    """Whether an agent can run ``command``, and if not, why (its own
    reason when it gives one)."""
    if not report:
        return {"supported": None, "reason": "agent_outdated"}
    group = GROUPS[command]
    for key in ("not_applicable", "unavailable"):
        reason = (report.get(key) or {}).get(group)
        if reason:
            return {"supported": False, "reason": str(reason)}
    if command in (report.get("commands") or []):
        return {"supported": True, "reason": None}
    return {"supported": False, "reason": "agent_outdated"}


def storage_support(host) -> Dict[str, Dict[str, Any]]:
    """Whether the storage host can run Drive, Contacts / Calendars and
    Notes from iCloud."""
    report = get_capability_report(host) if host is not None else None
    return {name: _reason(report, command) for name, command in STORAGE_TOOLS.items()}


def notes_macs(db: Session) -> List[Dict[str, Any]]:
    """The approved Macs whose agent can export Notes."""
    hosts = (
        db.query(models.Host)
        .filter(
            models.Host.platform.in_(kinds.DARWIN_PLATFORMS),
            models.Host.approval_status == "approved",
        )
        .order_by(models.Host.fqdn)
        .all()
    )
    found = []
    for host in hosts:
        support = _reason(get_capability_report(host), NOTES_COMMAND)
        found.append(
            {
                "id": str(host.id),
                "fqdn": host.fqdn,
                "supported": support["supported"],
                "reason": support["reason"],
            }
        )
    return found


def tools(row: Optional[models.CloudBackupEnable]) -> Dict[str, Any]:
    return (cloud.parse_json(row.tools) if row is not None else None) or {}


def kind_counts(db: Session, account: models.CloudBackupAccount, counts) -> None:
    """Add the account's kinds to the dashboard's counts (in place)."""
    now = cloud.now()
    for row in kinds.kinds_of(db, account.id).values():
        current = _current(db, row)
        retry_at = kind_tick.apple_retry_at(db, row) if current is None else None
        word = status_of(row, current, retry_at, now)
        if word in (cloud.RUNNING, cloud.WAITING_CODE, "cooling_down"):
            counts["running"] += 1
        elif word == cloud.NEEDS_SIGN_IN:
            counts["needs_sign_in"] += 1
        elif word == cloud.STATE_FAILED:
            counts["failed"] += 1
        elif word == cloud.STATE_OK:
            counts["ok"] += 1
