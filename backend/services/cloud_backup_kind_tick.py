# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""More of iCloud (ROADMAP 27.5): the schedule and the results of Drive,
Contacts, Calendars and Notes.

Called from the iCloud Photos pass (``cloud_backup_tick.start_due``) every
five minutes, with the target's free download slots:

1. a Drive sign-in older than about 30 days has run out: the kind reads
   "Needs sign-in" and is not scheduled until someone presses Connect; five
   days before, it is warned about once (log, audit, e-mail when configured);
2. each kind that is on and due -- ``interval_hours`` after its last good
   run (an hour after a failure), inside its UTC window when it has one --
   or asked for by "Run now" is started.  Drive, Contacts / Calendars and
   Notes from iCloud share the target's slots with the captures and the
   photo downloads; a Notes export on a Mac runs there and takes no slot;
3. when Apple refuses Drive's download, it is tried again after 24.12's
   cooldowns, schedule on or off;
4. Notes from iCloud are not started on schedule while Apple refuses the
   account's Photos sign-in (they use it): each try would be one more sign-in.

A run's result lands on its kind, never on the account's Photos status: an
authentication failure is "Needs sign-in", never "nothing new".
"""

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.services import cloud_backup_jobs as cloud
from backend.services import cloud_backup_kinds as kinds
from backend.services import cloud_backup_tick as tick

logger = logging.getLogger(__name__)

FAILED_RETRY = timedelta(hours=1)
DRIVE_LAPSED_MESSAGE = (
    "The iCloud Drive sign-in has run out (it lasts about 30 days). Press "
    "Connect and enter the two-factor code to carry on."
)
_DETAIL_LIMIT = 100


def _last(db: Session, row: models.CloudBackupKind):
    return (
        db.query(models.CloudBackupRun)
        .filter(
            models.CloudBackupRun.account_id == row.account_id,
            models.CloudBackupRun.kind == row.kind,
            models.CloudBackupRun.action == kinds.scheduled_action(row),
            models.CloudBackupRun.status.in_(cloud.FINAL),
        )
        .order_by(models.CloudBackupRun.queued_at.desc())
        .first()
    )


def apple_retry_at(db: Session, row: models.CloudBackupKind) -> Optional[datetime]:
    """When Drive's download Apple refused is tried again (24.12's cooldowns)."""
    if row.kind != kinds.DRIVE:
        return None
    refused = tick.apple_refusals(db, row.account_id, kind=row.kind)
    if not refused or (len(refused) >= tick.APPLE_MAX_TRIES and not row.enabled):
        return None
    cooldown = tick.APPLE_COOLDOWNS[min(len(refused), len(tick.APPLE_COOLDOWNS)) - 1]
    last = refused[0]
    return (last.finished_at or last.queued_at) + cooldown


def ready(account: models.CloudBackupAccount, row: models.CloudBackupKind) -> bool:
    """Whether the kind has what a run needs: a sign-in, a password, a Mac.
    Notes from iCloud need the Apple ID password (and the account's sign-in,
    which a run reports as "Needs sign-in" when it is gone)."""
    if row.state == cloud.STATE_NEEDS_SIGN_IN:
        return False
    if row.kind == kinds.DRIVE:
        return row.session_created_at is not None
    if row.kind in kinds.DAV_KINDS:
        return bool(account.app_password_ref)
    if kinds.notes_in_cloud(row):
        return bool(account.password_ref)
    return row.export_host_id is not None


def waits_for_photos_sign_in(
    db: Session, account: models.CloudBackupAccount, row: models.CloudBackupKind
) -> bool:
    """Notes from iCloud use the account's Photos sign-in.  While Apple wants
    a new one and refuses sign-ins (2026-12-29), a scheduled Notes run would
    be one more refused sign-in that keeps Apple's block going: it waits for
    the operator's Connect on the Photos row instead."""
    return (
        kinds.notes_in_cloud(row) and tick.sign_in_not_before(db, account) is not None
    )


def due(
    db: Session,
    account: models.CloudBackupAccount,
    row: models.CloudBackupKind,
    now: datetime,
) -> bool:
    """Whether the kind's scheduled run may start now."""
    if row.run_requested_at is not None:
        return ready(account, row)
    if not ready(account, row) or not tick.in_window(row, now):
        return False
    if waits_for_photos_sign_in(db, account, row):
        return False
    retry = apple_retry_at(db, row)
    if retry is not None:
        return now >= retry
    if not row.enabled:
        return False
    last = _last(db, row)
    if last is None:
        return True
    ended = last.finished_at or last.queued_at
    if last.status != cloud.OK:
        return now >= ended + FAILED_RETRY
    return now >= ended + timedelta(hours=max(1, row.interval_hours or 24))


def lapse_drive(row: models.CloudBackupKind, now: datetime) -> bool:
    """A Drive sign-in past its 30 days reads "Needs sign-in"."""
    if not kinds.drive_lapsed(row, now) or row.state == cloud.STATE_NEEDS_SIGN_IN:
        return False
    row.state = cloud.STATE_NEEDS_SIGN_IN
    row.state_message = DRIVE_LAPSED_MESSAGE
    row.updated_at = now
    return True


def _email_drive(db: Session, account: models.CloudBackupAccount, ends) -> bool:
    try:
        # pylint: disable=import-outside-toplevel
        from backend.persistence.tenant_context import (  # noqa: PLC0415
            get_active_tenant,
        )
        from backend.services.email_service import email_service  # noqa: PLC0415

        recipients = tick._managers(db)  # pylint: disable=protected-access
        if not email_service.is_enabled() or not recipients:
            return False
        values = {"account": account.display_name, "date": ends.strftime("%Y-%m-%d")}
        tenant = get_active_tenant()
        return tick.send_to_managers(
            db,
            recipients,
            lambda: (
                _("iCloud Drive sign-in ends soon: sign in again"),
                _(
                    "The iCloud Drive sign-in for %(account)s ends around "
                    "%(date)s. After that, SysManage cannot download its "
                    "iCloud Drive until someone signs in again.\n\nOpen "
                    "Backups, then Cloud backup, and press Connect on its "
                    "Drive line. You will need the Apple ID's two-factor code."
                )
                % values,
            ),
            str(tenant) if tenant else None,
        )
    except Exception:  # pylint: disable=broad-except
        logger.exception("iCloud Drive sign-in warning e-mail failed")
        return False


def warn_drive(
    db: Session,
    account: models.CloudBackupAccount,
    row: models.CloudBackupKind,
    now: datetime,
) -> bool:
    """Warn once per Drive sign-in, five days before it runs out."""
    if not kinds.drive_expiring(row, now) or row.session_warned_at is not None:
        return False
    row.session_warned_at = now
    ends = kinds.drive_expires_at(row)
    sent = _email_drive(db, account, ends)
    logger.warning(
        "iCloud Drive sign-in for cloud backup account %s ends around %s "
        "(e-mailed: %s)", account.id, ends, sent,
    )  # fmt: skip
    # pylint: disable=import-outside-toplevel
    from backend.services.audit_service import (  # noqa: PLC0415
        ActionType,
        AuditService,
        EntityType,
    )

    AuditService.log(
        db=db,
        action_type=ActionType.UPDATE,
        entity_type=EntityType.BACKUP,
        entity_id=str(account.id),
        entity_name=account.display_name,
        description="iCloud Drive sign-in expiry warning",
        details={"expires_at": ends.isoformat(), "emailed": sent},
        commit=False,
    )
    return True


def _start(db: Session, account, row, now: datetime) -> bool:
    actor = "run now" if row.run_requested_at is not None else "system"
    try:
        kinds.queue_kind_run(db, account, row, kinds.scheduled_action(row), actor)
    except cloud.CloudBackupRefused as refused:
        logger.warning(
            "Cloud backup %s for account %s not started: %s",
            row.kind, account.id, refused,
        )  # fmt: skip
        return False
    except Exception:  # pylint: disable=broad-except
        logger.exception("Cloud backup %s for account %s failed to queue",
                         row.kind, account.id)  # fmt: skip
        return False
    finally:
        row.run_requested_at = None
    return True


def start_due_kinds(db: Session, target, now: datetime, free: int) -> int:
    """Queue the kinds that are due; Drive, Contacts, Calendars and Notes
    from iCloud within ``free`` slots, Notes from a Mac on that Mac."""
    started = 0
    accounts = {}
    for row in kinds.kinds_for_target(db, target.id):
        account = accounts.get(row.account_id)
        if account is None:
            account = accounts[row.account_id] = (
                db.query(models.CloudBackupAccount)
                .filter(models.CloudBackupAccount.id == row.account_id)
                .first()
            )
        lapse_drive(row, now)
        warn_drive(db, account, row, now)
        uses_slot = not kinds.notes_on_mac(row)
        if uses_slot and started >= free:
            continue
        if kinds.pending_kind(db, row.account_id, row.kind):
            continue
        if due(db, account, row, now) and _start(db, account, row, now):
            started += 1 if uses_slot else 0
    return started


# --- results ---------------------------------------------------------------------


def _int(value: Any) -> Optional[int]:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _details(payload: Dict[str, Any]) -> Optional[str]:
    """What the Backups page says about a good run: the address books and
    calendars found, the notes left out (locked) -- bounded."""
    raw = payload.get("details")
    if not isinstance(raw, dict):
        return None
    kept: Dict[str, Any] = {}
    for key, value in list(raw.items())[:20]:
        if not isinstance(key, str) or len(key) > 40:
            continue
        if isinstance(value, list):
            kept[key] = [str(v)[:200] for v in value[:_DETAIL_LIMIT]]
        elif isinstance(value, (int, str)) and not isinstance(value, bool):
            kept[key] = value if isinstance(value, int) else value[:500]
    return json.dumps(kept)


def _good(row: models.CloudBackupKind, run, payload: Dict[str, Any], now) -> None:
    row.state, row.state_message = cloud.STATE_OK, None
    if run.action in (kinds.CONNECT, kinds.CHECK):
        row.session_created_at = now
        row.session_warned_at = None
        return
    row.last_good_at = now
    if row.kind != kinds.DRIVE and row.session_created_at is None:
        row.session_created_at = now  # the password (or the Mac) worked
    items, size = _int(payload.get("items_local")), _int(payload.get("bytes_local"))
    if items is not None:
        row.items_local = items
    if size is not None:
        row.bytes_local = size
    details = _details(payload)
    if details is not None:
        row.details = details


def record_kind_result(db: Session, run, payload: Dict[str, Any], status: str) -> None:
    """A kind's run ended: its status on the kind, never on Photos."""
    row = kinds.kind_row(db, run.account_id, run.kind)
    if row is None:
        return  # turned off meanwhile; the run itself is kept
    now = cloud.now()
    row.updated_at = now
    if status == cloud.NEEDS_SIGN_IN:
        row.state, row.state_message = cloud.STATE_NEEDS_SIGN_IN, run.message
        if run.action in (kinds.CONNECT, kinds.CHECK):
            row.session_created_at = None
        return
    if status == cloud.FAILED:
        if row.state != cloud.STATE_NEEDS_SIGN_IN:
            row.state = cloud.STATE_FAILED
        row.state_message = run.message
        return
    _good(row, run, payload, now)
