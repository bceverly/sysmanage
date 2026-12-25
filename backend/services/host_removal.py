# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Delete one host: what DELETE /host/{id} does once the caller may, shared
with the hosts grid's bulk delete (ROADMAP 28.5) so the two cannot drift."""

from sqlalchemy.orm import Session, sessionmaker

from backend.persistence import db, models
from backend.services import backup_gone as _backup_gone
from backend.services import volume_owner_credentials as _volume_owner
from backend.services.audit_service import AuditService, EntityType


def remove_host(session: Session, host: models.Host, userid: str, user_id) -> None:
    """Delete ``host`` from the tenant's database (``session``, committed
    here), keeping its backups' record (28.24), drop its tenant binding and
    audit the delete on the main database (the audit trail is server-wide)."""
    host_id = str(host.id)
    # Read before deleting (ObjectDeletedError).
    fqdn = host.fqdn
    _backup_gone.retain_host(session, host_id, userid)
    # Its volume owner password goes with it (OpenBAO entry deleted once the
    # row's removal is committed).
    volume_owner_path = _volume_owner.clear(session, host.id)
    session.query(models.Host).filter(models.Host.id == host.id).delete()
    session.commit()
    if volume_owner_path and not _volume_owner.delete_entry(volume_owner_path):
        # OpenBAO down: the path (never the password) is kept and retried in
        # the background until the entry is gone (28.17).
        from backend.services import automation_secret_deletes  # noqa: PLC0415

        automation_secret_deletes.record(volume_owner_path)

    # Phase 13.1: drop the host->tenant index binding so no stale row lingers
    # (background dispatch would otherwise keep routing a now-deleted host).
    # Inert (no-op) in single-tenant mode / when the licensed engine isn't loaded.
    from backend.services import host_tenant_index  # noqa: PLC0415

    host_tenant_index.unbind_host(host_id)

    audit_local = sessionmaker(autocommit=False, autoflush=False, bind=db.get_engine())
    with audit_local() as audit_session:
        AuditService.log_delete(
            db=audit_session,
            user_id=user_id,
            username=userid,
            entity_type=EntityType.HOST,
            entity_id=host_id,
            entity_name=fqdn,
        )
