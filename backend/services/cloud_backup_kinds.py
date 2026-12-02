# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""More of iCloud: Drive, Contacts, Calendars and Notes (ROADMAP 27.5).

An iCloud account (24.12) gains KINDS beside Photos, each turned on
separately with its own schedule and status, and each driven by its own
open-source tool:

* **Drive** -- rclone's ``iclouddrive`` backend on the backup storage host,
  ``rclone copy`` into ``icloud-<id>/drive`` (never ``sync``, never a
  ``--delete`` option: the agent refuses a command line holding one).  It
  needs the Apple ID's own password and a two-factor sign-in, which lasts
  about 30 days.  Its rclone configuration is encrypted with a key of its
  own, kept in OpenBAO and released to the run that needs it;
* **Contacts** and **Calendars** -- vdirsyncer over CardDAV / CalDAV on the
  storage host, with an APP-SPECIFIC password (no two-factor prompt, works
  with Advanced Data Protection on), into ``icloud-<id>/contacts`` and
  ``/calendars``.  One way only: iCloud is read-only to it and nothing
  deleted in iCloud is deleted locally;
* **Notes** -- no iCloud API: a managed Mac signed into the Apple ID
  exports them (Markdown per note, attachments beside it) into the agent's
  own directory, which that Mac's backups carry.

Nothing is ever deleted or changed in iCloud, and nothing downloaded is
deleted locally.  Every secret is fetched by the agent for one run, over
HTTPS (``cloud_backup_secrets``), never sent in a command.
"""

import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.services import cloud_backup_jobs as cloud
from backend.websocket.messages import CommandType

DRIVE, CONTACTS, CALENDARS, NOTES = "drive", "contacts", "calendars", "notes"
KINDS = (DRIVE, CONTACTS, CALENDARS, NOTES)
DAV_KINDS = (CONTACTS, CALENDARS)
CONNECT, CHECK, DOWNLOAD, EXPORT = "connect", "check", "download", "export"
# What each kind's jobs are: a sign-in or a password check, then the run.
ACTIONS = {
    DRIVE: (CONNECT, DOWNLOAD),
    CONTACTS: (CHECK, DOWNLOAD),
    CALENDARS: (CHECK, DOWNLOAD),
    NOTES: (CHECK, EXPORT),
}
SCHEDULED = {DRIVE: DOWNLOAD, CONTACTS: DOWNLOAD, CALENDARS: DOWNLOAD, NOTES: EXPORT}
COMMANDS = {
    DRIVE: CommandType.CLOUD_DRIVE_RUN,
    CONTACTS: CommandType.CLOUD_DAV_RUN,
    CALENDARS: CommandType.CLOUD_DAV_RUN,
    NOTES: CommandType.CLOUD_NOTES_EXPORT,
}
# The capability group (sysmanage-agent core/capabilities.py) each needs.
COMMAND_NAMES = {kind: command.value for kind, command in COMMANDS.items()}

PASSWORD, APP_PASSWORD, DRIVE_KEY = "password", "app_password", "drive_key"
SECRETS = (PASSWORD, APP_PASSWORD, DRIVE_KEY)

# rclone's iCloud trust token lasts about 30 days (icloudpd's two months):
# warn this long before, and show "Needs sign-in" once it has run out.
DRIVE_SESSION_LIFETIME = timedelta(days=30)
DRIVE_WARN_BEFORE = timedelta(days=5)
DARWIN_PLATFORMS = ("macOS", "Darwin")


def valid_kind(kind: Any) -> str:
    if kind not in KINDS:
        raise cloud.CloudBackupRefused(404, _("Unknown kind of iCloud data"))
    return kind


def allowed_secrets(kind: Optional[str], action: str) -> Tuple[str, ...]:
    """The secrets a run of ``kind`` / ``action`` may be given, each once."""
    if kind is None:  # Photos (24.12): the Apple ID password, to icloudpd
        return (PASSWORD,)
    if kind == DRIVE:
        # A sign-in writes the password into rclone's encrypted
        # configuration; a download only opens that configuration.
        return (PASSWORD, DRIVE_KEY) if action == CONNECT else (DRIVE_KEY,)
    if kind in DAV_KINDS:
        return (APP_PASSWORD,)
    return ()  # Notes: the Mac reads its own database


def kind_row(
    db: Session, account_id: Any, kind: str
) -> Optional[models.CloudBackupKind]:
    return (
        db.query(models.CloudBackupKind)
        .filter(
            models.CloudBackupKind.account_id == account_id,
            models.CloudBackupKind.kind == kind,
        )
        .first()
    )


def kinds_of(db: Session, account_id: Any) -> Dict[str, models.CloudBackupKind]:
    rows = (
        db.query(models.CloudBackupKind)
        .filter(models.CloudBackupKind.account_id == account_id)
        .all()
    )
    return {row.kind: row for row in rows}


def _host(db: Session, host_id: Any) -> Optional[models.Host]:
    try:
        key = uuid.UUID(str(host_id))
    except ValueError:
        return None
    return db.query(models.Host).filter(models.Host.id == key).first()


def notes_mac(db: Session, host_id: Any) -> models.Host:
    """The managed Mac that exports Notes, or a plain refusal."""
    host = _host(db, host_id) if host_id else None
    if host is None:
        raise cloud.CloudBackupRefused(
            422, _("Choose the Mac that exports this account's notes")
        )
    if (host.platform or "") not in DARWIN_PLATFORMS:
        raise cloud.CloudBackupRefused(
            422, _("Notes can only be exported on a Mac signed into the Apple ID")
        )
    if host.approval_status != "approved":
        raise cloud.CloudBackupRefused(409, _("That Mac is not approved yet"))
    return host


def _same_apple_id_elsewhere(
    db: Session, account: models.CloudBackupAccount, kind: str
) -> Optional[models.CloudBackupAccount]:
    """Another account of the same Apple ID that already brings this kind
    home: Drive, Contacts, Calendars and Notes belong to the Apple ID, not
    to one of its photo libraries."""
    others = (
        db.query(models.CloudBackupAccount)
        .filter(
            models.CloudBackupAccount.target_id == account.target_id,
            models.CloudBackupAccount.id != account.id,
        )
        .all()
    )
    for other in others:
        if other.apple_id.lower() == account.apple_id.lower() and kind_row(
            db, other.id, kind
        ):
            return other
    return None


def upsert(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    account: models.CloudBackupAccount,
    kind: str,
    settings: Dict[str, Any],
    actor: str,
) -> models.CloudBackupKind:
    """Turn a kind on, or change its schedule."""
    kind = valid_kind(kind)
    row = kind_row(db, account.id, kind)
    if row is None:
        other = _same_apple_id_elsewhere(db, account, kind)
        if other is not None:
            raise cloud.CloudBackupRefused(
                409,
                _("This is already on for another account of the same Apple ID: %s")
                % other.display_name,
            )
        row = models.CloudBackupKind(
            id=uuid.uuid4(),
            account_id=account.id,
            kind=kind,
            state=cloud.STATE_NEW,
            created_by=actor,
            created_at=cloud.now(),
        )
        db.add(row)
    if kind == NOTES:
        mac = notes_mac(db, settings.get("export_host_id"))
        if row.export_host_id is not None and str(row.export_host_id) != str(mac.id):
            # Another Mac: its check starts again.
            row.state, row.state_message, row.session_created_at = (
                cloud.STATE_NEW,
                None,
                None,
            )
        row.export_host_id = mac.id
    row.enabled = bool(settings.get("enabled", True))
    row.interval_hours = int(settings.get("interval_hours") or 24)
    row.window_start_hour = settings.get("window_start_hour")
    row.updated_at = cloud.now()
    db.flush()
    return row


def pending_kind(db: Session, account_id: Any, kind: str) -> bool:
    return cloud.pending(db, account_id=account_id, kind=kind)


def directory_of(kind: str) -> Optional[str]:
    """The kind's directory inside the account's own (``icloud-<id>``); Notes
    are kept on the Mac."""
    return None if kind == NOTES else kind


def parameters_for(
    account: models.CloudBackupAccount,
    row: models.CloudBackupKind,
    target: models.BackupTarget,
) -> Dict[str, Any]:
    """What the agent is sent: names it checks again, never a secret."""
    parameters: Dict[str, Any] = {
        "account_id": str(account.id),
        "kind": row.kind,
        "apple_id": account.apple_id,
        "dir_name": cloud.valid_dir(account.dir_name),
    }
    if row.kind != NOTES:
        parameters["storage_path"] = target.storage_path
    return parameters


def _needs(account: models.CloudBackupAccount, row: models.CloudBackupKind) -> None:
    """Refuse a job whose secret is not in OpenBAO yet."""
    if row.kind == DRIVE and not account.password_ref:
        raise cloud.CloudBackupRefused(
            409, _("Add the Apple ID password to this account first")
        )
    if row.kind in DAV_KINDS and not account.app_password_ref:
        raise cloud.CloudBackupRefused(
            409, _("Add an app-specific password to this account first")
        )


def _where(db: Session, row: models.CloudBackupKind):
    """``(target, host)`` the kind's job runs on: the storage host, or for
    Notes the Mac."""
    target, storage = cloud.target_and_storage(db)
    if row.kind != NOTES:
        if not cloud.enabled(db, target.id):
            raise cloud.CloudBackupRefused(
                409, _("Enable iCloud backup on the storage host first")
            )
        return target, storage
    return target, notes_mac(db, row.export_host_id)


def queue_kind_run(
    db: Session,
    account: models.CloudBackupAccount,
    row: models.CloudBackupKind,
    action: str,
    actor: str,
) -> models.CloudBackupRun:
    """Send one job of a kind: a sign-in or check, a download, an export."""
    if action not in ACTIONS[row.kind]:
        raise cloud.CloudBackupRefused(422, _("That job does not apply here"))
    _needs(account, row)
    target, host = _where(db, row)
    if pending_kind(db, account.id, row.kind):
        raise cloud.CloudBackupRefused(
            409, _("A job for this account is already queued or running")
        )
    run = cloud._queue(  # pylint: disable=protected-access
        db,
        target,
        host,
        action,
        parameters_for(account, row, target),
        actor,
        account,
        command=COMMANDS[row.kind],
        kind=row.kind,
    )
    if row.kind == DRIVE and action == CONNECT:
        _new_drive_key(row)
    return run


def _new_drive_key(row: models.CloudBackupKind) -> None:
    """A new sign-in writes a new rclone configuration, encrypted with a new
    key; the old key goes from OpenBAO."""
    # pylint: disable=import-outside-toplevel
    from backend.services import cloud_backup_secrets as secrets  # noqa: PLC0415

    old = row.secret_ref
    row.secret_ref = secrets.store_drive_key(row.account_id)
    secrets.delete_password(old)


def remove_kind(db: Session, row: models.CloudBackupKind) -> Optional[str]:
    """Turn a kind off.  What it downloaded stays where it is; its queued
    jobs end; the OpenBAO path of its key is returned to delete after the
    commit."""
    db.query(models.CloudBackupRun).filter(
        models.CloudBackupRun.account_id == row.account_id,
        models.CloudBackupRun.kind == row.kind,
        models.CloudBackupRun.status.in_(cloud.PENDING),
    ).update(
        {"status": cloud.FAILED, "finished_at": cloud.now(), "mfa_code": None,
         "message": "turned off"},
        synchronize_session=False,
    )  # fmt: skip
    reference = row.secret_ref
    db.delete(row)
    return reference


def drive_expires_at(row: models.CloudBackupKind):
    if row.kind != DRIVE or row.session_created_at is None:
        return None
    return row.session_created_at + DRIVE_SESSION_LIFETIME


def drive_expiring(row: models.CloudBackupKind, now) -> bool:
    ends = drive_expires_at(row)
    return ends is not None and now >= ends - DRIVE_WARN_BEFORE


def drive_lapsed(row: models.CloudBackupKind, now) -> bool:
    ends = drive_expires_at(row)
    return ends is not None and now >= ends


def kinds_for_target(db: Session, target_id: Any) -> List[models.CloudBackupKind]:
    """Every kind of every account on the target, oldest account first."""
    return (
        db.query(models.CloudBackupKind)
        .join(
            models.CloudBackupAccount,
            models.CloudBackupAccount.id == models.CloudBackupKind.account_id,
        )
        .filter(models.CloudBackupAccount.target_id == target_id)
        .order_by(models.CloudBackupAccount.created_at, models.CloudBackupKind.kind)
        .all()
    )
