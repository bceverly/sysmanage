# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Operator-blind backup keys for tenants (ROADMAP 28.5, MULTITENANT_SAAS).

Decided by Bryan, 2026-12-23:

* the tenant gives SysManage the PUBLIC half of a key it holds itself; new
  repositories of its hosts are encrypted to it (restate ``--encrypt-to``,
  the escrow-keyed model of the server's own backup, 25.9).  Backups need
  only the public key; the server never holds the secret one, so the
  operator running the service cannot read them;
* restoring, browsing, a full-read verification and a drill need the secret
  key.  First by runbook, offline: SysManage refuses them with the way to do
  it by hand, and keeps running the checks that need no key (the metadata
  check, the storage host's checks);
* an optional escrow copy for the operator: the tenant's secret key, sealed
  on the tenant's own machine to the operator's escrow public key
  (``multitenancy.operator_escrow_key`` in sysmanage.yaml, a file the
  operator controls).  The server stores it and cannot open it.  Without
  one, saving a key needs the tenant to confirm the warning that a lost key
  means backups nobody can read;
* existing repositories (Bryan, 2026-12-24): a policy switches to the
  tenant's key by starting a FRESH repository encrypted to it, before its
  next capture (``encrypt_first``); the repository before it is never
  re-encrypted in place.  When that one holds snapshots it stays read-only
  as the policy's previous repository, restorable the operator's way (its
  keys in OpenBAO, or none when it was plain) while it is kept.  A host
  that still keeps an earlier repository goes on backing up where it is --
  a backup is never stopped -- until that one is retired;
* the operator's escrow public key stays a file named in sysmanage.yaml
  (Bryan, 2026-12-24), never a database row a tenant administrator could
  change;
* multi-tenant (MULTITENANT_SAAS) only, through the Pro+ backup engine's
  ``tenant_key_encryption``.  A lapsed license never stops a backup (the
  public key stays on the policy) nor a restore (the runbook needs nothing
  from SysManage).
"""

import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, overload

from sqlalchemy.orm import Session, object_session

from backend.config import config
from backend.i18n import N_, _
from backend.persistence import models
from backend.persistence.tenant_context import get_active_tenant
from backend.services import backup_escrow, backup_key_kinds
from backend.services import backup_jobs as jobs
from backend.services import backup_sealed_copy as sealed_copy

logger = logging.getLogger(__name__)

ENGINE_HOOK = "tenant_key_encryption"
CONFIG_KEY = "operator_escrow_key"
MAX_KEY_BYTES = 64 * 1024

# The refusal for restore, browse, What changed, drills and clones of a
# tenant-keyed repository (the server's own backup has ESCROW_ONLY).
TENANT_KEY_ONLY = N_(
    "This backup is encrypted to your organization's own backup key, which "
    "SysManage never holds. Restore it by hand with restate and that key, as "
    "the tenant restore runbook describes."
)


class TenantKeyRefused(ValueError):
    """The request cannot be done (said why)."""

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(when: Optional[datetime]) -> Optional[str]:
    return when.isoformat() + "Z" if when is not None else None


def multitenant() -> bool:
    """A tenant of a multi-tenant (MULTITENANT_SAAS) server is in scope."""
    if not config.is_multitenancy_enabled():
        return False
    # pylint: disable=import-outside-toplevel
    from backend.multitenancy import seam  # noqa: PLC0415

    return seam.is_engine_present() and bool(get_active_tenant())


def engine():
    """backup_engine when it can encrypt to a tenant's key, else None."""
    found = backup_escrow.backup_engine()
    return found if found is not None and hasattr(found, ENGINE_HOOK) else None


def applies() -> bool:
    return multitenant() and engine() is not None


def current(db: Session) -> Optional[models.BackupTenantKey]:
    """The key new repositories use, or None."""
    return (
        db.query(models.BackupTenantKey)
        .filter(models.BackupTenantKey.retired_at.is_(None))
        .order_by(models.BackupTenantKey.saved_at.desc())
        .first()
    )


def refusal_text(policy) -> str:
    """Why SysManage cannot read this escrow-keyed repository, translated."""
    if getattr(policy, "tenant_keyed", False):
        return _(TENANT_KEY_ONLY)
    # pylint: disable=import-outside-toplevel
    from backend.api.backups import ESCROW_ONLY  # noqa: PLC0415

    return _(ESCROW_ONLY)


@overload
def refusal_code(code: str, policy) -> str: ...


@overload
def refusal_code(code: None, policy) -> None: ...


def refusal_code(code: Optional[str], policy) -> Optional[str]:
    """A clone, rebuild or transfer refusal for a repository SysManage cannot
    read names the right key: ``tenant_keyed`` for the tenant's own."""
    if code == "escrow_keyed" and getattr(policy, "tenant_keyed", False):
        return "tenant_keyed"
    return code


# --- the tenant's public key ---------------------------------------------


def inspect_key(armored: Any) -> Tuple[str, Optional[str], str]:
    """``(fingerprint, user id, kind)`` of a public key the tenant pasted:
    one OpenPGP key that can encrypt, or a restate post-quantum public key."""
    if not isinstance(armored, str) or len(armored.encode("utf-8")) > MAX_KEY_BYTES:
        raise TenantKeyRefused(_("Paste one public key"), 422)
    if backup_key_kinds.is_secret_key(armored) or "PRIVATE KEY" in armored:
        raise TenantKeyRefused(
            _(
                "That is a SECRET key. Paste only the PUBLIC key: SysManage must "
                "never hold the secret one"
            ),
            422,
        )
    if backup_key_kinds.is_pq_public(armored):
        key_id = backup_key_kinds.pq_key_id(armored)
        if not key_id:
            raise TenantKeyRefused(_("Paste one public key"), 422)
        return key_id, None, backup_key_kinds.POST_QUANTUM
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_breakglass  # noqa: PLC0415

    try:
        fingerprint, uid = backup_breakglass.inspect_recipient(armored)
    except (
        backup_breakglass.BreakGlassRefused,
        backup_breakglass.BreakGlassError,
    ) as refused:
        raise TenantKeyRefused(str(refused), 422) from refused
    return fingerprint, uid, backup_key_kinds.OPENPGP


def _key_view(row: Optional[models.BackupTenantKey]) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    return {
        "id": str(row.id),
        "fingerprint": row.fingerprint,
        "kind": row.key_kind,
        "uid": row.uid,
        "public_key": row.public_key,
        "saved_at": _iso(row.saved_at),
        "saved_by": row.saved_by,
        "retired_at": _iso(row.retired_at),
        "retired_by": row.retired_by,
        "escrow": _escrow_view(row),
    }


def _escrow_view(row: models.BackupTenantKey) -> Optional[Dict[str, Any]]:
    if not row.escrow_sealed:
        return None
    return {
        "recipient": row.escrow_recipient,
        "saved_at": _iso(row.escrow_saved_at),
        "saved_by": row.escrow_saved_by,
    }


def tenant_keyed_policies(db: Session) -> List[models.BackupPolicy]:
    return (
        db.query(models.BackupPolicy)
        .filter(models.BackupPolicy.tenant_keyed.is_(True))
        .all()
    )


def waiting_policies(db: Session) -> List[models.BackupPolicy]:
    """Policies still backing up to a repository the service can read."""
    return (
        db.query(models.BackupPolicy)
        .filter(
            models.BackupPolicy.tenant_keyed.is_(False),
            models.BackupPolicy.server_preset.is_(False),
        )
        .all()
    )


def previous_sealed(policy) -> bool:
    """The repository kept before a tenant-keyed one was encrypted to keys
    SysManage holds in OpenBAO: reading it needs those keys, released the
    usual way (it was never re-encrypted to the tenant's)."""
    if not (getattr(policy, "tenant_keyed", False) and policy.previous_repository_dir):
        return False
    db = object_session(policy)
    if db is None:
        return False
    return (
        db.query(models.BackupPolicyKey.id)
        .filter(
            models.BackupPolicyKey.policy_id == policy.id,
            models.BackupPolicyKey.key_ref.isnot(None),
            models.BackupPolicyKey.retired_at.is_(None),
        )
        .first()
        is not None
    )


def _move(db: Session, policy, row: models.BackupTenantKey) -> bool:
    """One tenant-keyed policy onto ``row`` (same repository, as a rotation
    does); False when the engine refused (logged)."""
    host = db.query(models.Host).filter(models.Host.id == policy.host_id).first()
    if host is None:
        return False
    try:
        engine().tenant_key_encryption(db, policy, host, _engine_key(row), True)
    except Exception as refused:  # pylint: disable=broad-except
        logger.exception(
            "Backups of host %s stay on the earlier tenant key: %s", host.id, refused
        )
        return False
    return True


def _engine_key(row: models.BackupTenantKey) -> Dict[str, Any]:
    return {
        "public_key": row.public_key,
        "fingerprint": row.fingerprint,
        "kind": row.key_kind,
    }


def save_key(
    db: Session, armored: str, who: str, understood: bool
) -> Tuple[models.BackupTenantKey, int]:
    """Set the tenant's key: new repositories use it, and repositories on
    the previous one move to it for their new snapshots.  Returns the new
    row and how many policies moved.  The caller audits and commits."""
    if not applies():
        raise TenantKeyRefused(not_available_text(), 402 if multitenant() else 404)
    if not understood:
        raise TenantKeyRefused(
            _(
                "Confirm that you understand: if this key is lost, nobody, not "
                "even the operator, can restore these backups"
            ),
            422,
        )
    fingerprint, uid, kind = inspect_key(armored)
    old = current(db)
    if old is not None and old.fingerprint == fingerprint:
        return old, 0
    now = _now()
    if old is not None:
        old.retired_at, old.retired_by = now, (who or "")[:255] or None
    row = models.BackupTenantKey(
        public_key=armored.strip() + "\n",
        fingerprint=fingerprint,
        key_kind=kind,
        uid=(uid or "")[:255] or None,
        saved_at=now,
        saved_by=(who or "")[:255] or None,
        lost_key_ack_by=(who or "")[:255] or None,
    )
    db.add(row)
    db.flush()
    moved = sum(1 for policy in tenant_keyed_policies(db) if _move(db, policy, row))
    return row, moved


def retire_key(db: Session, who: str) -> Optional[models.BackupTenantKey]:
    """Stop using the tenant's key for NEW repositories.  Repositories
    already on it keep it: SysManage cannot re-encrypt them."""
    row = current(db)
    if row is not None:
        row.retired_at, row.retired_by = _now(), (who or "")[:255] or None
    return row


def no_key_text() -> str:
    return _("Set your backup key first")


def not_available_text() -> str:
    if not multitenant():
        return _("Your own backup keys are for tenants of a multi-tenant server")
    return _("Your own backup keys need the Professional+ backup engine")


# --- the escrow copy -------------------------------------------------------

_OPERATOR_CACHE: Dict[str, Any] = {}


def operator_escrow() -> Optional[Dict[str, Any]]:
    """The operator's escrow public key named in sysmanage.yaml, or None:
    ``{"fingerprint", "uid", "public_key", "key_ids"}``."""
    path = (config.get_multitenancy_config() or {}).get(CONFIG_KEY)
    if not path or not isinstance(path, str):
        return None
    try:
        stamp = (path, os.stat(path).st_mtime_ns)
        if _OPERATOR_CACHE.get("stamp") == stamp:
            return _OPERATOR_CACHE["value"]
        with open(path, "r", encoding="utf-8") as handle:
            public = handle.read(MAX_KEY_BYTES + 1)
        fingerprint, uid, _kind = inspect_key(public)
        found = {
            "fingerprint": fingerprint,
            "uid": uid,
            "public_key": public.strip() + "\n",
            "key_ids": sorted(sealed_copy.encryption_key_ids(public)),
        }
    except (OSError, TenantKeyRefused, sealed_copy.SealedCopyRefused) as failed:
        logger.exception(
            "The operator's escrow key %s cannot be used: %s", path, failed
        )
        return None
    _OPERATOR_CACHE.update(stamp=stamp, value=found)
    return found


def save_escrow(db: Session, sealed: str, who: str) -> models.BackupTenantKey:
    """Keep the tenant's sealed copy of its current key.  The caller audits
    and commits."""
    row = current(db)
    if row is None:
        raise TenantKeyRefused(no_key_text())
    operator = operator_escrow()
    if operator is None:
        raise TenantKeyRefused(_("The operator has not set up an escrow key"))
    try:
        found = sealed_copy.recipients(sealed)
    except sealed_copy.SealedCopyRefused as refused:
        raise TenantKeyRefused(str(refused), 422) from refused
    if not found & set(operator["key_ids"]):
        raise TenantKeyRefused(
            _("That copy is not sealed to the operator's escrow key"), 422
        )
    row.escrow_sealed = sealed.strip() + "\n"
    row.escrow_recipient = operator["fingerprint"]
    row.escrow_saved_at = _now()
    row.escrow_saved_by = (who or "")[:255] or None
    return row


def remove_escrow(db: Session) -> Optional[models.BackupTenantKey]:
    row = current(db)
    if row is not None:
        row.escrow_sealed = row.escrow_recipient = None
        row.escrow_saved_at = row.escrow_saved_by = None
    return row


# --- what the page shows ---------------------------------------------------


def status(db: Session) -> Dict[str, Any]:
    """The Backups page card.  ``applies`` False hides it (a single-tenant
    server, or no engine that can do it)."""
    if not multitenant():
        return {"applies": False}
    if engine() is None:
        return {"applies": False, "multitenant": True}
    row = current(db)
    operator = operator_escrow()
    earlier = (
        db.query(models.BackupTenantKey)
        .filter(models.BackupTenantKey.retired_at.isnot(None))
        .order_by(models.BackupTenantKey.saved_at.desc())
        .all()
    )
    return {
        "applies": True,
        "multitenant": True,
        "key": _key_view(row),
        "earlier_keys": [_key_view(key) for key in earlier],
        "hosts": len(tenant_keyed_policies(db)),
        "waiting": len(waiting_policies(db)) if row is not None else 0,
        "operator_escrow": (
            {k: operator[k] for k in ("fingerprint", "uid", "public_key")}
            if operator
            else None
        ),
        "lost_key_risk": row is not None and not row.escrow_sealed,
        **_reading_in_app(db),
    }


def _reading_in_app(db: Session) -> Dict[str, Any]:
    """The key host (reads in the app) and the moved hosts that can switch
    to the tenant's key in place (backup_key_host, backup_tenant_switch)."""
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_key_host, backup_tenant_switch  # noqa: PLC0415

    return {
        "key_host": backup_key_host.view(db),
        "switch_offers": backup_tenant_switch.offers(db),
    }


# --- before a repository's first capture -----------------------------------


def encrypt_first(db: Session, policy, host) -> Optional[bool]:
    """A tenant with its own key gets it on every repository of its hosts,
    in a FRESH repository before anything more is written (the engine keeps
    the one before read-only when it holds snapshots).  None when this does
    not apply (the pool's own encrypt-first may still); True when the
    capture must wait: the policy was keyed now (its new job files go
    first), or a repository not yet written could not be keyed (logged,
    retried every pass -- never written in the clear)."""
    if getattr(policy, "server_preset", False) or getattr(
        policy, "tenant_keyed", False
    ):
        return None
    if not multitenant():
        return None
    row = current(db)
    if row is None:
        return None
    # A move keeps the repository's key; once moved, a switch in place waits
    # for an administrator (backup_tenant_switch).
    from backend.services import (
        backup_tenant_switch,
    )  # noqa: PLC0415  pylint: disable=import-outside-toplevel

    if backup_tenant_switch.holds(db, policy):
        return None
    eng = engine()
    if eng is None:
        logger.warning(
            "Host %s's repository is not on the tenant's key: no engine", host.id
        )
        return None
    has_snapshots = jobs.current_repository_has_snapshots(db, policy)
    if not _switch(db, eng, policy, host, row, has_snapshots):
        # One with snapshots goes on as it was: a backup is never stopped.
        return None if has_snapshots else True
    policy.tenant_keyed = True
    logger.info(
        "Host %s now backs up to a new repository encrypted to the tenant's key",
        host.id,
    )
    return True


def _switch(db: Session, eng, policy, host, row, has_snapshots: bool) -> bool:
    """The engine's fresh tenant-keyed repository for ``policy``; False when
    it refused (logged; tried again next pass)."""
    try:
        db.flush()  # a new policy needs its id for its key row
        eng.tenant_key_encryption(db, policy, host, _engine_key(row), has_snapshots)
    except Exception as refused:  # pylint: disable=broad-except
        if has_snapshots:
            logger.warning(
                "Host %s keeps backing up to its current repository: moving it "
                "to a new one on the tenant's key failed (%s); tried again next "
                "pass",
                host.id,
                refused,
            )
        else:
            logger.exception(
                "Encrypting host %s's new repository to the tenant's key failed; "
                "its first backup waits",
                host.id,
            )
        return False
    return True


# --- telling the backup managers -------------------------------------------


def _changed_mail(who: str, fingerprint: str, removed: bool):
    """``(subject, body)`` in the current language."""
    if removed:
        return _("Your organization's backup key was removed"), _(
            "%(who)s stopped using your organization's own backup key "
            "(%(fingerprint)s) for new backups. New hosts' backups are now "
            "encrypted with keys the service holds. Backups already encrypted "
            "to your key still need its secret key to restore. If you did not "
            "expect this, check the audit log at once."
        ) % {"who": who, "fingerprint": fingerprint}
    return _("Your organization's backup key was changed"), _(
        "%(who)s set a new backup key for your organization (%(fingerprint)s). "
        "New backups are encrypted to it, and only its secret key can restore "
        "them. If you did not expect this, check the audit log and set your "
        "own key again at once."
    ) % {"who": who, "fingerprint": fingerprint}


def notify(db: Session, who: str, fingerprint: str, removed: bool = False) -> bool:
    """Mail the tenant's backup managers that its key changed (only when
    e-mail is configured): someone who could swap the key could make the
    tenant's next backups unreadable to it.  Never raises."""
    try:
        # pylint: disable=import-outside-toplevel
        from backend.services import user_language  # noqa: PLC0415
        from backend.services.email_service import email_service  # noqa: PLC0415

        if not email_service.is_enabled():
            return False
        recipients = backup_escrow.backup_managers(db)
        tenant_id = get_active_tenant()
        return bool(recipients) and user_language.send_in_their_languages(
            db,
            recipients,
            lambda: _changed_mail(who, fingerprint, removed),
            lambda to, subject, body: email_service.send_email(
                to, subject, body, tenant_id=tenant_id
            ),
        )
    except Exception:  # pylint: disable=broad-except
        logger.exception("The tenant backup key notice could not be sent")
        return False
