# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The Apple ID password and the two-factor code (ROADMAP 24.12).

The PASSWORD goes straight from the add-account form to OpenBAO under the
tenant's own path (``store_password``); the database keeps only that path.
It never travels in a job's command (commands sit in the database-backed
message queue): the storage host's agent asks for it over HTTPS with its own
host credentials (``POST /api/agent/cloud-backup-secret``) at the moment
icloudpd prompts for it, and ``release_password`` decides, the way
``backup_key_release`` does for backup keys:

* the run exists, belongs to the asking host, is an account job that is still
  queued or running;
* it was SENT within ``RELEASE_WINDOW``, and its password was not released
  before (``password_released_at``) -- once per run;

and every release is audited by the caller.

The TWO-FACTOR CODE an operator types in the Backups page is held on the run
(``mfa_code``) only until the waiting job collects it
(``POST /api/agent/cloud-backup-code``); it is cleared the moment it is
handed over, and refused once ``CODE_WINDOW`` has passed.
"""

import logging
import secrets as token_source
import uuid
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence import models
from backend.services import cloud_backup_jobs as cloud
from backend.services import openbao_health
from backend.services import queue_clock
from backend.services import tenant_secret_scope
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

RELEASE_WINDOW = timedelta(hours=1)
# How long a job waits for an operator's code before giving up.
CODE_WINDOW = timedelta(minutes=15)
SECRET_TYPE = "cloud_backup"
ACCOUNT_ACTIONS = (
    cloud.CONNECT,
    cloud.DOWNLOAD,
    cloud.RECONCILE,
    cloud.LIBRARIES,
    "check",  # 27.5: Contacts / Calendars check their app-specific password
)


class SecretRefused(Exception):
    """Why a run gets no password or code; ``status`` is the HTTP status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _tenant_scope() -> str:
    """The OpenBAO subpath for this tenant (``server`` when the server is not
    multi-tenant): one tenant's passwords never sit in another's."""
    # pylint: disable=import-outside-toplevel
    from backend.persistence.tenant_context import get_active_tenant  # noqa: PLC0415

    tenant = get_active_tenant()
    return str(tenant) if tenant else "server"


def _vault(vault=None):
    if vault is not None:
        return vault
    # pylint: disable=import-outside-toplevel
    from backend.services.vault_service import VaultService  # noqa: PLC0415

    return VaultService()


def store_password(account_id: Any, password: str, vault=None) -> str:
    """Put the Apple ID password in OpenBAO; return its path."""
    if not password:
        raise cloud.CloudBackupRefused(422, _("Enter the Apple ID password"))
    return _store(f"cloud-backup/{account_id}", password, vault)


def store_app_password(account_id: Any, password: str, vault=None) -> str:
    """The app-specific password Contacts and Calendars use (27.5), beside
    the Apple ID password; its path."""
    text = (password or "").strip()
    if not text:
        raise cloud.CloudBackupRefused(422, _("Enter the app-specific password"))
    return _store(f"cloud-backup/{account_id}/app-password", text, vault)


def store_drive_key(account_id: Any, vault=None) -> str:
    """A new random key for Drive's encrypted rclone configuration (27.5);
    its path.  Only the run that needs it ever sees it."""
    key = token_source.token_hex(32)
    return _store(f"cloud-backup/{account_id}/drive-key", key, vault)


def _store(name: str, value: str, vault=None) -> str:
    stored = _vault(vault).store_secret(
        secret_name=name,
        secret_data=value,
        secret_type=SECRET_TYPE,
        secret_subtype=_tenant_scope(),
    )
    reference = stored.get("vault_path") if isinstance(stored, dict) else None
    if not reference:
        raise cloud.CloudBackupRefused(
            503,
            openbao_health.explain(
                _("OpenBAO did not say where it stored the password")
            ),
        )
    return reference


def delete_password(reference: Optional[str], vault=None) -> None:
    """Remove a password from OpenBAO (account deleted or password replaced).
    A failure is logged, never raised: the account goes either way."""
    if not reference:
        return
    try:
        _vault(vault).delete_secret(reference)
    except Exception as error:  # pylint: disable=broad-exception-caught
        logger.warning(
            "Could not delete a cloud backup account's OpenBAO entry: %s", error
        )


def read_password(reference: Optional[str], vault=None) -> str:
    if not reference:
        raise SecretRefused(409, _("This account has no password in OpenBAO"))
    if tenant_secret_scope.is_foreign(reference):  # keys per tenant (27.4)
        raise SecretRefused(
            403, _("This backup key belongs to another tenant and cannot be released")
        )
    stored = _vault(vault).retrieve_secret(reference)
    content = stored.get("content") if isinstance(stored, dict) else None
    if not isinstance(content, str) or not content:
        raise SecretRefused(
            503,
            openbao_health.explain(_("OpenBAO does not hold this account's password")),
        )
    return content


def run_for(db: Session, host_id: str, run_id: Any) -> models.CloudBackupRun:
    try:
        key = uuid.UUID(str(run_id))
    except ValueError:
        key = None
    run = (
        db.query(models.CloudBackupRun).filter(models.CloudBackupRun.id == key).first()
        if key
        else None
    )
    if run is None or str(run.host_id) != str(host_id):
        # The same answer for "no such run" and "not yours".
        raise SecretRefused(404, _("No such cloud backup run for this host"))
    return run


def _check_live(db: Session, run: models.CloudBackupRun, now: datetime) -> None:
    if run.action not in ACCOUNT_ACTIONS or run.account_id is None:
        raise SecretRefused(409, _("This cloud backup run does not sign in"))
    if run.status not in cloud.PENDING:
        raise SecretRefused(409, _("This cloud backup run has already ended"))
    started = queue_clock.clock_start(
        queue_clock.delivery(db, run.command_id), run.queued_at
    )
    if started and now - started > RELEASE_WINDOW:
        raise SecretRefused(409, _("This cloud backup run is too old"))


def _account(db: Session, run: models.CloudBackupRun) -> models.CloudBackupAccount:
    account = (
        db.query(models.CloudBackupAccount)
        .filter(models.CloudBackupAccount.id == run.account_id)
        .first()
    )
    if account is None:
        raise SecretRefused(409, _("This cloud backup account was deleted"))
    return account


def release_password(
    db: Session, host_id: str, run_id: Any, now: Optional[datetime] = None, vault=None
) -> str:
    """The account's password for this host's own pending run, once."""
    return release_secret(db, host_id, run_id, "password", now=now, vault=vault)


def _released(run: models.CloudBackupRun) -> list:
    return [n for n in (run.released_secrets or "").split(",") if n]


def _reference(db: Session, run, account, which: str) -> Optional[str]:
    if which == "password":
        return account.password_ref
    if which == "app_password":
        return account.app_password_ref
    # pylint: disable=import-outside-toplevel
    from backend.services import cloud_backup_kinds as kinds  # noqa: PLC0415

    row = kinds.kind_row(db, account.id, run.kind) if run.kind else None
    return row.secret_ref if row is not None else None


def release_secret(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    db: Session,
    host_id: str,
    run_id: Any,
    which: str,
    now: Optional[datetime] = None,
    vault=None,
) -> str:
    """One secret for this host's own pending run, once: the Apple ID
    password, the app-specific password (Contacts, Calendars) or Drive's
    configuration key -- only one the run's kind and job use (27.5)."""
    # pylint: disable=import-outside-toplevel
    from backend.services import cloud_backup_kinds as kinds  # noqa: PLC0415

    now = now or cloud.now()
    run = run_for(db, host_id, run_id)
    _check_live(db, run, now)
    row = kinds.kind_row(db, run.account_id, run.kind) if run.kind else None
    if which not in kinds.allowed_secrets(
        run.kind, run.action, in_cloud=kinds.notes_in_cloud(row)
    ):
        raise SecretRefused(409, _("This cloud backup run does not use that secret"))
    released = _released(run)
    if which in released or (which == "password" and run.password_released_at):
        raise SecretRefused(409, _("This run's password was already released"))
    account = _account(db, run)
    try:
        value = read_password(_reference(db, run, account, which), vault=vault)
    except SecretRefused:
        raise
    except Exception as error:  # the vault's own message says why
        logger.exception("Cloud backup run %s: its OpenBAO entry is unreadable", run.id)
        raise SecretRefused(503, str(error)) from error
    if which == "password":
        run.password_released_at = now
    run.released_secrets = ",".join(released + [which])
    logger.info(
        "Cloud backup %s released to host %s for run %s",
        # codeql[py/clear-text-logging-sensitive-data] which secret was released (the word password or key) and to which host, never its value
        sanitize_log(which),
        sanitize_log(host_id),
        run.id,
    )
    return value


def submit_code(
    _db: Session, run: models.CloudBackupRun, code: str, now: Optional[datetime] = None
) -> None:
    """An operator's two-factor code for a job that is waiting for one."""
    now = now or cloud.now()
    code = cloud.valid_code(code)
    if run.status != cloud.WAITING_CODE:
        raise cloud.CloudBackupRefused(409, _("This sign-in is not waiting for a code"))
    asked = run.code_requested_at
    if asked is not None and now - asked > CODE_WINDOW:
        raise cloud.CloudBackupRefused(
            409, _("This sign-in waited too long; press Connect again")
        )
    run.mfa_code = code


def release_code(
    db: Session, host_id: str, run_id: Any, now: Optional[datetime] = None
) -> Optional[str]:
    """The operator's code for this host's waiting job, once; ``None`` while
    nobody has typed it yet (the agent asks again)."""
    now = now or cloud.now()
    run = run_for(db, host_id, run_id)
    if run.action != cloud.CONNECT or run.status not in cloud.PENDING:
        raise SecretRefused(409, _("This cloud backup run does not take a code"))
    if run.code_requested_at is None:
        run.code_requested_at = now
        run.status = cloud.WAITING_CODE
    if now - run.code_requested_at > CODE_WINDOW:
        raise SecretRefused(409, _("No two-factor code was entered in time"))
    code = run.mfa_code
    if not code:
        return None
    run.mfa_code = None
    run.code_released_at = now
    run.status = cloud.RUNNING
    return code
