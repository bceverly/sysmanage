# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A tenant's quota on the operator's backup storage pool (ROADMAP 27.4).

Multi-tenancy is the MULTITENANT_SAAS ``multitenancy_engine``'s: the operator
puts a tenant on a pool (registry), which makes the tenant a target on its own
directory there (``backup_target.pool_id``) and a quota (``backup_quota``),
both in the tenant's own database.  This module is the open-source side:

* usage is metered from the repository usage report -- each repository's
  size as restate's ``du`` reported it after its last prune -- summed over
  the tenant's pool targets, once a scheduler pass, with a daily sample kept
  for billing; a repository left there (its policy deleted, its host moved)
  counts until the storage host no longer has it (``backup_pool_usage``);
* what that usage MEANS (ok / near / over / blocked) is the engine's
  (``backup_quota_state``); without the engine there is no multi-tenancy and
  nothing is enforced -- a lapse never stops a backup;
* once blocked, only NEW captures stop, loudly (an error in the log, an audit
  entry, an e-mail to the backup managers, the target's warning that the
  Backup health alert reads).  Restores, browsing, key export, tenant export
  and existing snapshots are never asked about: "never hold safety hostage";
* the plan's minimum retention (``min_keep_last``) is honored by every prune
  whatever the license, as a legal hold is, and "Snapshots to keep" cannot be
  set below it;
* the pool target's paths are the operator's: a tenant cannot point its
  target into another tenant's directory, nor delete it;
* a host's first backup on a pool is encrypted (Pro+ backup_engine) before
  anything is written, with its key in the tenant's own OpenBAO path.
"""

import logging
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session, object_session

from backend.i18n import _
from backend.persistence import models
from backend.services import backup_jobs as jobs
from backend.services import backup_pool_usage as pool_usage
from backend.services import user_language

logger = logging.getLogger(__name__)

ENGINE_HOOK = "backup_quota_state"
OK, NEAR, OVER, BLOCKED, UNKNOWN = "ok", "near", "over", "blocked", "unknown"
WARNINGS = {NEAR: "quota_near", OVER: "quota_over", BLOCKED: "quota_blocked"}
_LOCKED_FIELDS = ("storage_path", "host_mount_point", "zfs_dataset")
GB = 1_000_000_000


def engine():
    """The loaded multitenancy engine with backup quotas, or None."""
    # pylint: disable=import-outside-toplevel
    from backend.multitenancy import seam  # noqa: PLC0415

    module = seam.engine_module()
    return module if hasattr(module, ENGINE_HOOK) else None


def is_pool_target(target: Optional[models.BackupTarget]) -> bool:
    return target is not None and bool(getattr(target, "pool_id", None))


def pool_targets(db: Session) -> List[models.BackupTarget]:
    return [t for t in jobs.targets(db) if is_pool_target(t)]


def quota_row(db: Session) -> Optional[models.BackupQuota]:
    return db.query(models.BackupQuota).order_by(models.BackupQuota.created_at).first()


def usage_bytes(
    db: Session, target_ids: List[Any], now: Optional[datetime] = None
) -> Optional[int]:
    """Bytes the tenant holds on its pool targets: every repository there as
    its usage report last sized it -- off-site copies kept there and moves
    still copying in included -- and every repository left there by a
    deleted policy or a move until it is gone (``backup_pool_usage``).  0
    with nothing there; None while nothing is sized."""
    return pool_usage.total(db, target_ids, now)


def _state(
    row: Optional[models.BackupQuota], now: datetime
) -> Optional[Dict[str, Any]]:
    eng = engine()
    if eng is None or row is None:
        return None
    return eng.backup_quota_state(
        row.used_bytes, row.quota_bytes, row.alert_percent, row.grace_days,
        row.over_since, now,
    )  # fmt: skip


def _iso(value) -> Optional[str]:
    return value.isoformat() if value else None


def view(db: Session, target: models.BackupTarget) -> Optional[Dict[str, Any]]:
    """The quota a pool target counts against, for its card; None for the
    tenant's own storage."""
    if not is_pool_target(target):
        return None
    row = quota_row(db)
    if row is None:
        return None
    state = _state(row, jobs.now()) or {}
    return {
        "quota_bytes": row.quota_bytes,
        "used_bytes": row.used_bytes,
        "percent": state.get("percent"),
        "state": state.get("state"),
        "over_since": _iso(state.get("over_since")),
        "blocks_at": _iso(state.get("blocks_at")),
        "min_keep_last": row.min_keep_last,
        "alert_percent": row.alert_percent,
        "grace_days": row.grace_days,
        "metered_at": _iso(row.metered_at),
    }


def warnings(db: Session, target: models.BackupTarget) -> List[str]:
    """The target's quota warning, when it has one."""
    shown = view(db, target)
    code = WARNINGS.get((shown or {}).get("state"))
    return [code] if code else []


def _sample(db: Session, row: models.BackupQuota, used: Optional[int], now) -> None:
    day = now.strftime("%Y-%m-%d")
    sample = db.query(models.BackupUsageSample).filter_by(day=day).first()
    if sample is None:
        sample = models.BackupUsageSample(day=day, updated_at=now)
        db.add(sample)
        db.flush()  # the next pass today finds it, never a second row
    sample.pool_id = row.pool_id
    sample.last_bytes = used
    if used is not None:
        sample.peak_bytes = max(sample.peak_bytes or 0, used)
    sample.quota_bytes = row.quota_bytes
    sample.updated_at = now


def meter(db: Session, now: Optional[datetime] = None, tenant_id=None) -> Optional[str]:
    """Measure the tenant's usage, keep the day's sample, and tell people when
    the state changes.  The state, or None without a quota or the engine.
    Called once a scheduler pass; never raises (logged)."""
    try:
        row = quota_row(db)
        if row is None or engine() is None:
            return None
        now = now or jobs.now()
        db.flush()  # this pass's results count
        used = usage_bytes(db, [t.id for t in pool_targets(db)], now)
        row.used_bytes = used
        row.metered_at = now
        state = _state(row, now) or {}
        row.over_since = state.get("over_since")
        _sample(db, row, used, now)
        current = state.get("state")
        if current not in (UNKNOWN, row.notified_state or OK):
            _announce(db, row, state, tenant_id)
            row.notified_state = current
        return current
    except Exception:  # pylint: disable=broad-except
        logger.exception("Backup quota metering failed")
        return None


def captures_blocked(db: Session, policy, now: Optional[datetime] = None) -> bool:
    """New captures of this policy are blocked: its target is a pool target
    and the tenant's grace period over quota has ended."""
    if not is_pool_target(jobs.target_of(db, policy)):
        return False
    eng = engine()
    state = _state(quota_row(db), now or jobs.now())
    return bool(eng is not None and state and eng.backup_capture_blocked(state))


def blocked_text() -> str:
    return _(
        "The backup storage is over its quota and the grace period has ended: "
        "new backups are blocked until usage is under the quota. Restores, "
        "browsing and key export still work."
    )


def refuse_capture(db: Session, policy) -> None:
    """409 for a new capture once blocked (Back up now)."""
    if captures_blocked(db, policy):
        logger.error("Backup capture of policy %s refused: over quota", policy.id)
        raise HTTPException(status_code=409, detail=blocked_text())


def retention_floor(policy) -> Optional[int]:
    """The plan's minimum snapshots kept, for a policy on a pool target --
    honored by every prune whatever the license, as a legal hold is."""
    db = object_session(policy)
    if db is None or not is_pool_target(jobs.target_of(db, policy)):
        return None
    row = quota_row(db)
    return int(row.min_keep_last) if row is not None and row.min_keep_last else None


def refuse_below_floor(db: Session, target, keep_last: int) -> None:
    """409 for "Snapshots to keep" below the plan's minimum."""
    if not is_pool_target(target):
        return
    row = quota_row(db)
    floor = row.min_keep_last if row is not None else None
    if floor and keep_last < floor:
        raise HTTPException(
            status_code=409,
            detail=_("The plan keeps at least %d snapshots; Snapshots to keep cannot "
                     "be lower") % floor,
        )  # fmt: skip


def refuse_pool_edit(target: models.BackupTarget, body: Any) -> None:
    """409 when a change would move a pool target off the tenant's own
    directory: its paths are the operator's."""
    if not is_pool_target(target):
        return
    for field in _LOCKED_FIELDS:
        wanted = getattr(body, field, None) or None
        if wanted != (getattr(target, field, None) or None):
            raise HTTPException(
                status_code=409,
                detail=_("This target is the operator's backup storage pool: its "
                         "paths cannot be changed"),
            )  # fmt: skip


def refuse_pool_delete(target: models.BackupTarget) -> None:
    if is_pool_target(target):
        raise HTTPException(
            status_code=409,
            detail=_("This target is the operator's backup storage pool; the "
                     "operator removes it"),
        )  # fmt: skip


def encrypt_first(db: Session, policy, host) -> bool:
    """Before a host's first backup on a pool, encrypt it (security on by
    default): its own key, made by the Pro+ backup engine and kept in the
    tenant's OpenBAO path.  True when the first capture must wait: it was
    turned on now (the new job files go first), or the engine could not make
    the key (OpenBAO down: retried every pass, logged -- a first backup written
    in the clear could never be encrypted afterwards).  Without the engine
    (unlicensed) the backup goes ahead: a lapse never stops a backup.  A
    tenant with its own backup key (28.5) gets that key instead, on any
    target."""
    # pylint: disable=import-outside-toplevel
    from backend.services import backup_tenant_key  # noqa: PLC0415

    keyed = backup_tenant_key.encrypt_first(db, policy, host)
    if keyed is not None:
        return keyed
    if (
        jobs.encrypted(policy)
        or getattr(policy, "server_preset", False)
        or not is_pool_target(jobs.target_of(db, policy))
        or jobs.current_repository_has_snapshots(db, policy)
    ):
        return False
    # pylint: disable=import-outside-toplevel
    from backend.services.backup_tick import _encryption_engine  # noqa: PLC0415

    eng = _encryption_engine()
    if eng is None or not hasattr(eng, "enable_encryption"):
        logger.warning(
            "Backup of host %s on a pool is not encrypted: no engine", host.id
        )
        return False
    try:
        eng.enable_encryption(db, policy, host)
    except Exception:  # pylint: disable=broad-except
        logger.exception(
            "Encrypting the first backup of host %s failed; it waits", host.id
        )
        return True
    # Nothing was written to the plain repository: there is nothing to keep.
    policy.previous_repository_dir = None
    logger.info("Backups of host %s on a pool encrypted before the first", host.id)
    return True


def _size(value: Optional[int]) -> str:
    return f"{(value or 0) / GB:.1f} GB"


def _messages(state: Dict[str, Any], used: str, quota: str):
    blocks = state.get("blocks_at")
    date = blocks.strftime("%Y-%m-%d") if blocks else ""
    values = {"used": used, "quota": quota, "date": date}
    texts = {
        NEAR: (
            _("Backup storage nearly full"),
            _("Backups on the storage pool use %(used)s of the %(quota)s quota. "
              "Lower Snapshots to keep, leave more out, or ask for a larger quota."),
        ),
        OVER: (
            _("Backup storage over quota"),
            _("Backups on the storage pool use %(used)s, over the %(quota)s quota. "
              "New backups stop on %(date)s unless usage falls under the quota. "
              "Restores and existing snapshots are not affected."),
        ),
        BLOCKED: (
            _("New backups blocked: backup storage over quota"),
            _("Backups on the storage pool use %(used)s, over the %(quota)s quota, "
              "and the grace period has ended: new backups are blocked. Restores, "
              "browsing, key export and existing snapshots still work."),
        ),
        OK: (
            _("Backup storage back within quota"),
            _("Backups on the storage pool use %(used)s of the %(quota)s quota "
              "again; new backups run as scheduled."),
        ),
    }  # fmt: skip
    subject, body = texts[state.get("state") or OK]
    return subject, body % values


def _announce(db: Session, row, state: Dict[str, Any], tenant_id) -> None:
    """Log, audit and e-mail one change of state."""
    current = state.get("state") or OK
    level = logging.ERROR if current == BLOCKED else logging.WARNING
    logger.log(
        logging.INFO if current == OK else level,
        "Backup quota state %s -> %s: %s of %s bytes",
        row.notified_state or OK, current, row.used_bytes, row.quota_bytes,
    )  # fmt: skip
    used, quota = _size(row.used_bytes), _size(row.quota_bytes)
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
        description=f"Backup quota {current}",
        details={"used_bytes": row.used_bytes, "quota_bytes": row.quota_bytes,
                 "blocks_at": _iso(state.get("blocks_at"))},  # fmt: skip
        commit=False,
    )
    _mail(db, lambda: _messages(state, used, quota), tenant_id)


def _mail(db: Session, compose: Callable[[], Tuple[str, str]], tenant_id) -> None:
    """To the backup managers, each in their own language (``compose()``
    gives ``(subject, body)`` in the language being written)."""
    try:
        # pylint: disable=import-outside-toplevel
        from backend.services.backup_escrow import (  # noqa: PLC0415
            _backup_managers,  # pylint: disable=protected-access
        )
        from backend.services.email_service import email_service  # noqa: PLC0415

        if not email_service.is_enabled():
            return
        user_language.send_in_their_languages(
            db,
            _backup_managers(db),
            compose,
            lambda to, subject, body: email_service.send_email(
                to, subject, body, tenant_id=tenant_id
            ),
        )
    except Exception:  # pylint: disable=broad-except
        logger.exception("Backup quota e-mail not sent")
