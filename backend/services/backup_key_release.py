# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Handing a host its policy's decryption keys for ONE job (24.6 S4).

A restore, snapshot listing or what-changed of an encrypted repository needs
the policy's secret key on the host for that run.  The key lives in OpenBAO
and is read by ``backup_keys_read`` in every edition.  It never travels in
the job's command: commands go through the database-backed message queue, and the run row keeps
its parameters, so a key there would sit in the server's database.  The run
only says ``needs_key``; the agent then fetches the keys over HTTPS with its
own host credentials (``POST /api/agent/backup-key``), and this module decides
whether to hand them over:

* the run exists, belongs to the asking host, is a restore / list / status /
  verify that asked for a key, and is still queued or running;
* it was SENT within ``RELEASE_WINDOW`` (a window-held run is not stale), and
  its keys were not released
  before (``key_released_at``) -- a key is handed out once per run;
* the policy's repository is encrypted.  The repository's keys are read in
  every edition (backup_keys_read): a lapsed license never locks anyone out
  of their own backups.  The snapshot SIGNER's key (sign runs) still needs
  backup_engine -- signing is Pro+.

Every release is audited with the run, the host and the key's fingerprint.
"""

import json
import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.i18n import _
from backend.licensing.migration_compat import missing_engine_detail
from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.persistence.tenant_context import tenant_scope
from backend.services import backup_jobs as jobs
from backend.services import backup_key_kinds
from backend.services import backup_keys_read
from backend.services import host_tenant_index
from backend.services import backup_signing
from backend.services import queue_clock

logger = logging.getLogger(__name__)

RELEASE_WINDOW = timedelta(hours=1)
# ``sign`` runs on the STORAGE host and gets the snapshot signer's secret
# key, not the repository's (Pro+ 24.6, backup_signing).
KEYED_ACTIONS = (
    jobs.RESTORE,
    jobs.LIST,
    jobs.STATUS,
    jobs.VERIFY,
    jobs.DIFF,
    backup_signing.SIGN,
    # A clone's storage-side run reads the snapshot where it is, and its
    # seed carries the key the new VM's installer decrypts it with (27.2).
    "clone",
    # A whole-host restore of this policy's snapshot onto ANOTHER enrolled
    # host (27.2): that host's own run, asked for with Restore Files.
    "transfer",
    # A rekey onto the post-quantum key (28.18): the old keys, and the
    # signer's keys for the indexes it rewrites (backup_rekey), and its
    # read-back with the post-quantum key alone.
    "rekey",
    "rekey_check",
    # A restore drill on the tenant's key host (28.5) while a repository
    # moved onto the tenant's key still has files on the older keys.
    "kh_drill",
)


class KeyRefused(Exception):
    """Why a run's keys are not released; ``status`` is the HTTP status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def _parameters(run: models.BackupRun) -> dict:
    try:
        value = json.loads(run.parameters) if run.parameters else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _run_for(db: Session, host_id: str, run_id: Any) -> models.BackupRun:
    try:
        key = uuid.UUID(str(run_id))
    except ValueError:
        key = None
    run = (
        db.query(models.BackupRun).filter(models.BackupRun.id == key).first()
        if key
        else None
    )
    if run is None or str(run.host_id) != str(host_id):
        # The same answer for "no such run" and "not yours": a host learns
        # nothing about another host's runs.
        raise KeyRefused(404, _("No such backup run for this host"))
    return run


def _check_run(db: Session, run: models.BackupRun, now: datetime) -> None:
    if run.action not in KEYED_ACTIONS or not _parameters(run).get("needs_key"):
        raise KeyRefused(409, _("This backup run does not need a key"))
    if run.status not in jobs.PENDING:
        raise KeyRefused(409, _("This backup run has already ended"))
    if run.key_released_at is not None:
        raise KeyRefused(409, _("This backup run's key was already released"))
    # From when the command was SENT, not queued: a run a closed maintenance
    # window held for hours (a scheduled verification) is fresh when it goes.
    started = queue_clock.clock_start(
        queue_clock.delivery(db, run.command_id), run.queued_at
    )
    if started and now - started > RELEASE_WINDOW:
        raise KeyRefused(409, _("This backup run is too old to release its key"))


def release(
    db: Session, host_id: str, run_id: Any, now: Optional[datetime] = None
) -> List[str]:
    """The armored secret keys for this host's own pending run, once."""
    return release_answer(db, host_id, run_id, now)["keys"]


def release_answer(
    db: Session, host_id: str, run_id: Any, now: Optional[datetime] = None
) -> Dict[str, List[str]]:
    """``{"keys": [...]}`` for this host's own pending run, once -- and for a
    rekey also ``sign_keys``, the snapshot signer's (28.18)."""
    now = now or jobs.now()
    run = _run_for(db, host_id, run_id)
    _check_run(db, run, now)
    policy = (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.id == run.policy_id)
        .first()
    )
    if run.action == backup_signing.SIGN:
        return {"keys": _release_signer(db, run, policy, host_id, now)}
    if policy is None or not jobs.encrypted(policy):
        raise KeyRefused(409, _("This host's backups are not encrypted"))
    # In every edition, licensed or not: reading your own encrypted backups
    # never needs the Pro+ engine ("please don't hold someone's safety
    # hostage", Bryan, 2026-11-03).  Making and rotating keys still does.
    try:
        # As the host's own tenant (27.4): a key under another tenant's
        # OpenBAO path is refused, whatever the row says.
        with tenant_scope(host_tenant_index.tenant_for_host(host_id)):
            keys = backup_keys_read.secret_keys(policy, db=db)
    except Exception as error:  # the reader's own message says why
        logger.exception(
            "Backup key for run %s (host %s, policy %s) could not be read: %s",
            run.id,
            host_id,
            policy.id,
            error,
        )
        # The reader's text (OpenBAO paths, addresses) is in the log above;
        # the storage host gets a fixed message.
        raise KeyRefused(
            503, _("The backup key could not be read; see the server log for details")
        ) from error
    keys = _only_post_quantum(run, keys)
    answer = {"keys": keys}
    if run.action == "rekey":
        answer["sign_keys"] = _rekey_signers(db, policy)
    run.key_released_at = now
    logger.info(
        "Backup key %s released to host %s for run %s (%s)",
        policy.encrypt_fingerprint,
        host_id,
        run.id,
        run.action,
    )
    return answer


def _only_post_quantum(run: models.BackupRun, keys: List[str]) -> List[str]:
    """A rekey's read-back (``rekey_check``, a full-read check) proves the
    repository reads with the post-quantum key ALONE (28.18), so only those
    are handed out for it; restate then fails any file still on OpenPGP."""
    if run.action != "rekey_check":
        return keys
    found = [key for key in keys if backup_key_kinds.is_pq_secret(key)]
    if not found:
        raise KeyRefused(409, _("This host's backups have no post-quantum key"))
    return found


def _rekey_signers(db: Session, policy) -> List[str]:
    """The signer's secret keys for a rekey of a repository on a target that
    signs: restate signs again each index it rewrites, with each kind it was
    signed with, and refuses rather than leave a signature bad (restate
    5.5).  None when the target does not sign."""
    target = backup_signing.target_of(db, policy)
    if not backup_signing.signing_on(target):
        return []
    engine = module_loader.get_module("backup_engine")
    if engine is None or not hasattr(engine, "signing_secret_key"):
        raise KeyRefused(
            402,
            missing_engine_detail(
                "backup_engine",
                _("Signed backups need the Professional+ backup engine"),
            ),
        )
    try:
        if hasattr(engine, "signing_secret_keys"):
            return list(engine.signing_secret_keys(target))
        return [engine.signing_secret_key(target)]
    except Exception as error:  # the engine's own message says why
        logger.exception(
            "Snapshot signing keys for a rekey could not be read: %s", error
        )
        raise KeyRefused(
            503,
            _(
                "The snapshot signing key could not be read; see the server log for details"
            ),
        ) from error


def _release_signer(
    db: Session, run: models.BackupRun, policy, host_id: str, now: datetime
) -> List[str]:
    """The snapshot signer's secret key, for the target's own storage host."""
    target = backup_signing.target_of(db, policy) if policy is not None else None
    if not backup_signing.signing_on(target):
        raise KeyRefused(409, _("Snapshot signing is not turned on"))
    if str(target.storage_host_id) != str(host_id):
        raise KeyRefused(404, _("No such backup run for this host"))
    engine = module_loader.get_module("backup_engine")
    if engine is None or not hasattr(engine, "signing_secret_key"):
        raise KeyRefused(
            402,
            missing_engine_detail(
                "backup_engine",
                _("Signed backups need the Professional+ backup engine"),
            ),
        )
    try:
        if backup_signing.dual_wanted(db, policy) and hasattr(
            engine, "signing_secret_keys"
        ):
            # Both halves (restate 5.4, 28.18): sign_with twice.
            keys = list(engine.signing_secret_keys(target))
        else:
            keys = [engine.signing_secret_key(target)]
    except Exception as error:  # the engine's own message says why
        logger.exception(
            "Snapshot signing key for run %s (host %s) could not be read: %s",
            run.id,
            host_id,
            error,
        )
        # The reader's text (OpenBAO paths, addresses) is in the log above;
        # the storage host gets a fixed message.
        raise KeyRefused(
            503,
            _(
                "The snapshot signing key could not be read; "
                "see the server log for details"
            ),
        ) from error
    run.key_released_at = now
    logger.info(
        "Snapshot signing key %s released to storage host %s for run %s",
        target.sign_fingerprint,
        host_id,
        run.id,
    )
    return keys
