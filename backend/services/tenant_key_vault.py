# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Each tenant's backup keys in its own OpenBAO mount (ROADMAP 27.4).

Decided by Bryan 2026-12-02: a per-tenant KV mount, ``sysmanage-backup-<tenant
id>``, with its own policy, and that tenant's token -- holding only that
policy -- the only token that can read it.  The server's own token
(``sysmanage-server``) covers the shared mount, never these.

The licensed ``multitenancy_engine`` makes the mount, the policy and the token
(``ensure_tenant_backup_vault``), when the tenant is provisioned or its backups
first need a key; the token is kept with the tenant's other secrets.  This
module, in the open-source server so a lapse never locks anyone out of their
own backups, says WHERE a key is written and HOW a reference is read:

* writes go to the active tenant's mount with its token; when the mount
  cannot be made (no engine, OpenBAO not bootstrapped for it) they fall back
  to the shared mount under the tenant's path, as before, logged;
* a reference in a tenant mount is read with THAT tenant's token, and refused
  when it is not the tenant in scope;
* a reference in the shared mount (a key from before) is read with the
  server's token -- until the tenant's move has finished; then a backup key
  still pointing there is refused;
* ``migrate`` moves a tenant's existing backup keys (policy keys, signing
  keys, the off-site copy's keys and credentials) into its mount a few at a
  time: copy, check, re-point every row, commit, and only then delete the old
  copy.
"""

import logging
import uuid
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from backend.persistence import models
from backend.services import tenant_secret_scope

logger = logging.getLogger(__name__)

MOUNT_PREFIX = "sysmanage-backup-"
TOKEN_SECRET = "backup_vault_token"  # nosec B105  # the tenant-secret's name
ACCESSOR_SECRET = "backup_vault_accessor"  # nosec B105
MIGRATED_SETTING = "backup.key_vault_migrated"
ENGINE_HOOK = "ensure_tenant_backup_vault"
# The token role `make provision-bootstrap` makes (scripts/provision_bootstrap.py
# TENANT_VAULT_ROLE); OpenBAO says "unknown role <name>" until it exists.
TENANT_VAULT_ROLE = "sysmanage-tenant-backup"
NO_ROLE_MARK = f"unknown role {TENANT_VAULT_ROLE}"
# Secret types that are backup keys: these move, and their old copies stop
# being read once the move has finished.
BACKUP_SECRET_TYPES = ("backup_key", "backup_offsite")
MOVE_BATCH = 20


class KeyVaultRefused(Exception):
    """A reference this tenant may not read (now)."""


def _uuid(value: Any) -> Optional[str]:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError):
        return None


def mount_name(tenant_id: Any) -> str:
    return f"{MOUNT_PREFIX}{_uuid(tenant_id)}"


def tenant_of_reference(reference: Optional[str]) -> Optional[str]:
    """The tenant whose own mount holds ``reference``, or None (shared mount)."""
    first = str(reference or "").split("/", 1)[0]
    if not first.startswith(MOUNT_PREFIX):
        return None
    return _uuid(first[len(MOUNT_PREFIX) :])


def secret_type(reference: Optional[str]) -> Optional[str]:
    """``<type>`` of ``.../data/secrets/<type>/<scope>/<id>``."""
    parts = [part for part in str(reference or "").split("/") if part]
    for index in range(len(parts) - 4):
        if parts[index] == "data" and parts[index + 1] == "secrets":
            return parts[index + 2]
    return None


def _vault_service():
    # pylint: disable=import-outside-toplevel
    from backend.services.vault_service import VaultService  # noqa: PLC0415

    return VaultService()


def client_for_token(token: str, mount: Optional[str] = None):
    """A VaultService that acts with ``token`` (and writes into ``mount``)."""
    client = _vault_service()
    client.token = token
    client.session.headers["X-Vault-Token"] = token
    if mount:
        client.mount_path = mount
    return client


def _active_tenant() -> Optional[str]:
    # pylint: disable=import-outside-toplevel
    from backend.persistence.tenant_context import get_active_tenant  # noqa: PLC0415

    return _uuid(get_active_tenant())


def _token(tenant_id: str) -> Optional[str]:
    # pylint: disable=import-outside-toplevel
    from backend.config.secrets_service import get_tenant_secret  # noqa: PLC0415

    return get_tenant_secret(tenant_id, TOKEN_SECRET)


def _engine():
    # pylint: disable=import-outside-toplevel
    from backend.multitenancy import seam  # noqa: PLC0415

    module = seam.engine_module()
    return module if hasattr(module, ENGINE_HOOK) else None


def ensure(tenant_id: str) -> Optional[str]:
    """The tenant's vault token, asking the engine to make the mount, policy
    and token when there is none yet.  None when it cannot (logged)."""
    token = _token(tenant_id)
    if token:
        return token
    eng = _engine()
    if eng is None:
        return None
    try:
        eng.ensure_tenant_backup_vault(tenant_id)
    except Exception as error:  # pylint: disable=broad-except
        if NO_ROLE_MARK in str(error):
            # An installation from before 27.4 that has not rerun the
            # bootstrap: say the one step, not a traceback every pass.
            logger.warning(
                "The backup key mount of tenant %s waits: OpenBAO has no %s "
                "token role yet. Fix: on the SysManage server, run "
                "`make provision-bootstrap` once with the OpenBAO root token. "
                "Until then this tenant's backup keys stay in the shared mount.",
                tenant_id, TENANT_VAULT_ROLE,
            )  # fmt: skip
            return None
        logger.exception(
            "The backup key mount of tenant %s could not be made", tenant_id
        )
        return None
    return _token(tenant_id)


def vault_for_writes(tenant_id: Optional[str] = None):
    """Where a new backup key is written: the tenant's own mount, else (no
    tenant, or no mount yet) the shared mount as before."""
    tenant = _uuid(tenant_id) or _active_tenant()
    if not tenant:
        return _vault_service()
    token = ensure(tenant)
    if not token:
        logger.warning(
            "Backup key of tenant %s written to the shared mount: its own mount "
            "is not set up (rerun the OpenBAO provisioning bootstrap?)",
            tenant,
        )
        return _vault_service()
    return client_for_token(token, mount_name(tenant))


def migrated(tenant_id: Optional[str]) -> bool:
    if not tenant_id:
        return False
    # pylint: disable=import-outside-toplevel
    from backend.config.settings_service import get_tenant_setting  # noqa: PLC0415

    return bool(get_tenant_setting(tenant_id, MIGRATED_SETTING, default=False))


def vault_for_reference(reference: Optional[str], tenant_id: Optional[str] = None):
    """The client that may read ``reference``; KeyVaultRefused otherwise."""
    tenant = _uuid(tenant_id) or _active_tenant()
    owner = tenant_of_reference(reference)
    # Another tenant's path in the SHARED mount too (a key from before the
    # move): the server's token could read it, so refuse it here, for every
    # caller (27.4 lab proof, 2026-12-02: the signing key and the break-glass
    # export read through this without the key release's own check).
    if tenant and tenant_secret_scope.is_foreign(reference, tenant):
        raise tenant_secret_scope.ForeignSecret(
            tenant_secret_scope.reference_scope(reference)
        )
    if owner is None:
        if (
            tenant
            and secret_type(reference) in BACKUP_SECRET_TYPES
            and migrated(tenant)
        ):
            raise KeyVaultRefused("moved")
        return _vault_service()  # the shared mount: a key from before the move
    if tenant and owner != tenant:
        raise tenant_secret_scope.ForeignSecret(owner)
    token = _token(owner)
    if not token:
        raise KeyVaultRefused("no_token")
    return client_for_token(token, mount_name(owner))


_REF_COLUMNS = (
    ("BackupPolicy", "encrypt_key_ref"),
    ("BackupPolicyKey", "key_ref"),
    ("BackupTarget", "sign_key_ref"),
    ("BackupTarget", "sign_pq_key_ref"),
    ("BackupOffsiteKey", "key_ref"),
    ("BackupOffsiteCopy", "credentials_ref"),
)


def _rows(db: Session) -> List[Tuple[Any, str]]:
    found = []
    for model_name, column in _REF_COLUMNS:
        model = getattr(models, model_name)
        for row in db.query(model).filter(getattr(model, column).isnot(None)).all():
            found.append((row, column))
    return found


def pending(db: Session) -> List[str]:
    """References of this tenant's backup keys still in the shared mount."""
    refs = {getattr(row, column) for row, column in _rows(db)}
    return sorted(ref for ref in refs if ref and tenant_of_reference(ref) is None)


def _copy(old, new, reference: str, tenant: str) -> str:
    stored = old.retrieve_secret(reference)
    content = stored.get("content") if isinstance(stored, dict) else None
    if not isinstance(content, str) or not content:
        raise KeyVaultRefused("empty")
    made = new.store_secret(
        secret_name=stored.get("name") or "backup-key",
        secret_data=content,
        secret_type=stored.get("secret_type") or BACKUP_SECRET_TYPES[0],
        secret_subtype=stored.get("secret_subtype") or tenant,
    )
    moved = made.get("vault_path") if isinstance(made, dict) else None
    if not moved or (new.retrieve_secret(moved) or {}).get("content") != content:
        raise KeyVaultRefused("not_verified")
    return moved


def _repoint(db: Session, moved: Dict[str, str]) -> None:
    """Point every row that named a moved key at its new path."""
    for row, column in _rows(db):
        if getattr(row, column) in moved:
            setattr(row, column, moved[getattr(row, column)])


def _move_batch(db: Session, tenant: str, waiting: List[str], limit: int) -> int:
    """Copy up to ``limit`` waiting keys into the tenant's mount, re-point
    and commit their rows, then delete the old copies; how many moved."""
    token = ensure(tenant)
    if not token:
        return 0
    old, new = _vault_service(), client_for_token(token, mount_name(tenant))
    moved = {}
    for reference in waiting[:limit]:
        moved[reference] = _copy(old, new, reference, tenant)
    _repoint(db, moved)
    db.commit()
    for reference in moved:
        old.delete_secret(reference)
    if not pending(db):
        _mark_migrated(tenant, True)
    if moved:
        logger.info(
            "Moved %d backup keys of tenant %s to its mount", len(moved), tenant
        )
    return len(moved)


def migrate(
    db: Session, tenant_id: Optional[str] = None, limit: int = MOVE_BATCH
) -> int:
    """Move up to ``limit`` of the tenant's backup keys into its own mount;
    how many moved.  Commits the re-pointed rows before deleting an old copy,
    so a failure leaves every key readable where its row says.  Never raises."""
    tenant = _uuid(tenant_id) or _active_tenant()
    if not tenant:
        return 0
    try:
        waiting = [
            r for r in pending(db) if not tenant_secret_scope.is_foreign(r, tenant)
        ]
        if not waiting:
            # Finished only once the mount exists: until then new keys still
            # fall back to the shared mount and must stay readable there.
            if _token(tenant) and not migrated(tenant):
                _mark_migrated(tenant, True)
            return 0
        if migrated(
            tenant
        ):  # a key written to the shared mount since (an older engine)
            _mark_migrated(tenant, False)
        return _move_batch(db, tenant, waiting, limit)
    except Exception:  # pylint: disable=broad-except
        db.rollback()
        logger.exception("Moving the backup keys of tenant %s failed", tenant)
        return 0


def _mark_migrated(tenant: str, done: bool) -> None:
    # pylint: disable=import-outside-toplevel
    from backend.config.settings_service import set_tenant_setting  # noqa: PLC0415

    set_tenant_setting(tenant, MIGRATED_SETTING, done)
