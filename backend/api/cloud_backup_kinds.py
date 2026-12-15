# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""More of iCloud: Drive, Contacts, Calendars and Notes (ROADMAP 27.5,
Community).

An iCloud account (``cloud_backup``) gains kinds beside Photos, each turned
on separately with its own schedule and status.  Manage Cloud Backups:

* ``PUT /backups/cloud/accounts/{id}/kinds/{kind}`` -- turn a kind on, or
  change its schedule (Notes: the Mac that exports them);
* ``DELETE .../kinds/{kind}`` -- turn it off.  What it downloaded stays;
* ``POST .../kinds/{kind}/connect`` -- Drive: sign in (two-factor, the code
  entered as for Photos); Contacts and Calendars: check the app-specific
  password; Notes: check that the Mac syncs this Apple ID;
* ``POST .../kinds/{kind}/run-now`` -- download (or export) now.

Every change and run is audited.  Hidden on an air-gapped appliance, as
Photos is.
"""

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api import cloud_backup as account_api
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence.partitions import get_tenant_db
from backend.services import cloud_backup_jobs as cloud
from backend.services import cloud_backup_kind_tick as kind_tick
from backend.services import cloud_backup_kinds as kinds
from backend.services import cloud_backup_secrets as secrets
from backend.services import cloud_backup_views as views
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(JWTBearer())])

_LABELS = {
    kinds.DRIVE: "iCloud Drive",
    kinds.CONTACTS: "iCloud Contacts",
    kinds.CALENDARS: "iCloud Calendars",
    kinds.NOTES: "iCloud Notes",
}


class KindSettings(BaseModel):
    enabled: bool = True
    interval_hours: int = 24
    window_start_hour: Optional[int] = None
    # Notes: "cloud" (from iCloud itself, the default) or "mac" (exported by
    # the managed Mac signed into this Apple ID, ``export_host_id``).
    notes_source: Optional[str] = Field(default=None, pattern="^(cloud|mac)$")
    export_host_id: Optional[str] = Field(default=None, max_length=64)


def _kind(kind: str) -> str:
    try:
        return kinds.valid_kind(kind)
    except cloud.CloudBackupRefused as refused:
        raise account_api._refused(
            refused
        ) from refused  # pylint: disable=protected-access


def _guard(current_user) -> None:
    account_api._available()  # pylint: disable=protected-access
    account_api._require(current_user)  # pylint: disable=protected-access


def _row_or_404(db: Session, account, kind: str):
    row = kinds.kind_row(db, account.id, kind)
    if row is None:
        raise HTTPException(
            status_code=404, detail=_("This kind of iCloud data is not turned on")
        )
    return row


def _audit(db, current_user, account, description: str, details=None) -> None:
    account_api._audit(  # pylint: disable=protected-access
        db, current_user, account.id, account.display_name, description, details
    )


@router.put("/backups/cloud/accounts/{account_id}/kinds/{kind}")
def cloud_kind_set(
    account_id: str,
    kind: str,
    body: KindSettings,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Turn a kind on, or change its schedule."""
    _guard(current_user)
    kind = _kind(kind)
    account = account_api._account_or_404(
        db, account_id
    )  # pylint: disable=protected-access
    account_api._in_range(
        body.interval_hours, 1, 720, _("Interval (hours)")
    )  # pylint: disable=protected-access
    account_api._in_range(
        body.window_start_hour, 0, 23, _("Window start hour")
    )  # pylint: disable=protected-access
    try:
        kinds.upsert(db, account, kind, body.model_dump(), current_user.userid)
    except cloud.CloudBackupRefused as refused:
        db.rollback()
        raise account_api._refused(
            refused
        ) from refused  # pylint: disable=protected-access
    _audit(db, current_user, account, f"{_LABELS[kind]} backup settings saved",
           {"kind": kind, **body.model_dump()})  # fmt: skip
    db.commit()
    return views.account_dict(db, account)


@router.delete("/backups/cloud/accounts/{account_id}/kinds/{kind}")
def cloud_kind_off(
    account_id: str,
    kind: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Turn a kind off.  Its files stay where they are."""
    _guard(current_user)
    kind = _kind(kind)
    account = account_api._account_or_404(
        db, account_id
    )  # pylint: disable=protected-access
    row = _row_or_404(db, account, kind)
    reference = kinds.remove_kind(db, row)
    _audit(db, current_user, account, f"{_LABELS[kind]} backup turned off",
           {"kind": kind})  # fmt: skip
    db.commit()
    secrets.delete_password(reference)
    return views.account_dict(db, account)


@router.post("/backups/cloud/accounts/{account_id}/kinds/{kind}/connect")
def cloud_kind_connect(
    account_id: str,
    kind: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Drive: sign in with the two-factor code.  Contacts / Calendars:
    check the app-specific password.  Notes: check iCloud (the account's
    sign-in, Advanced Data Protection) or the Mac."""
    _guard(current_user)
    kind = _kind(kind)
    account = account_api._account_or_404(
        db, account_id
    )  # pylint: disable=protected-access
    row = _row_or_404(db, account, kind)
    action = kinds.CONNECT if kind == kinds.DRIVE else kinds.CHECK
    try:
        run = kinds.queue_kind_run(db, account, row, action, current_user.userid)
    except cloud.CloudBackupRefused as refused:
        db.rollback()
        raise account_api._refused(
            refused
        ) from refused  # pylint: disable=protected-access
    except Exception as error:  # OpenBAO could not keep Drive's new key
        db.rollback()
        logger.exception(
            "Could not start %s for iCloud account %s",
            sanitize_log(kind),
            sanitize_log(account_id),
        )
        raise HTTPException(
            status_code=503,
            detail=_("OpenBAO could not store the iCloud Drive configuration key"),
        ) from error
    _audit(db, current_user, account, f"{_LABELS[kind]} sign-in started",
           {"kind": kind, "run_id": str(run.id)})  # fmt: skip
    db.commit()
    return views.run_dict(run)


@router.post("/backups/cloud/accounts/{account_id}/kinds/{kind}/run-now")
def cloud_kind_run_now(
    account_id: str,
    kind: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Asks the scheduler for a run now; it starts once a slot is free."""
    _guard(current_user)
    kind = _kind(kind)
    account = account_api._account_or_404(
        db, account_id
    )  # pylint: disable=protected-access
    row = _row_or_404(db, account, kind)
    if not kind_tick.ready(account, row):
        raise HTTPException(status_code=409, detail=_not_ready(account, row))
    if kinds.pending_kind(db, account.id, kind):
        raise HTTPException(
            status_code=409,
            detail=_("A job for this account is already queued or running"),
        )
    row.run_requested_at = cloud.now()
    _audit(db, current_user, account, f"{_LABELS[kind]} download requested",
           {"kind": kind})  # fmt: skip
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_jobs  # noqa: PLC0415
    from backend.services import cloud_backup_tick  # noqa: PLC0415

    try:
        target, host = cloud.target_and_storage(db)
        cloud_backup_tick.start_due(db, target, host, backup_jobs.now())
    except cloud.CloudBackupRefused as refused:
        db.rollback()
        raise account_api._refused(
            refused
        ) from refused  # pylint: disable=protected-access
    db.commit()
    return views.account_dict(db, account)


def _not_ready(account, row) -> str:
    """Why a kind cannot run yet, as something to do."""
    if row.state == cloud.STATE_NEEDS_SIGN_IN:
        return _("This needs a new sign-in first (Connect)")
    if row.kind in kinds.DAV_KINDS and not account.app_password_ref:
        return _("Add an app-specific password to this account first")
    if kinds.notes_in_cloud(row):
        return _("Add the Apple ID password to this account first")
    if row.kind == kinds.NOTES:
        return _("Choose the Mac that exports this account's notes")
    return _("Sign in to this account first (Connect)")
