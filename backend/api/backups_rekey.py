# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Moving a host's existing backups onto its post-quantum key (ROADMAP
28.18, Pro+ backup_engine; see services/backup_rekey.py).

``GET /host/{id}/backup-rekey`` -- where the flow is;
``POST /host/{id}/backup-rekey/preview`` -- a dry run (what is left, how old);
``POST /host/{id}/backup-rekey/start`` -- rewrap every older file (again
after a failed or partial run: it resumes);
``POST /host/{id}/backup-rekey/drop-undo`` -- remove the proxy's undo
journal (the old RSA-wrapped session keys) once the repository read back
with the post-quantum key alone.  Each POST needs Manage Backups and is
audited; each answers 402 without the engine.
"""

from typing import Any, Callable, Dict, Tuple

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.api.backups import _audit, _host_or_404, _policy_of, _require
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.licensing.migration_compat import missing_engine_detail
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import backup_jobs as jobs
from backend.services import backup_rekey as rekey
from backend.services import backup_tick
from backend.services.audit_service import EntityType

router = APIRouter(dependencies=[Depends(JWTBearer())])

_REFUSALS: Dict[str, Tuple[int, Callable[[], str]]] = {
    "not_encrypted": (409, lambda: _("This host's backups are not encrypted")),
    "no_engine": (
        402,
        lambda: missing_engine_detail(
            "backup_engine",
            _("Moving backups onto a post-quantum key needs the Professional+ "
              "backup engine"),  # fmt: skip
        ),
    ),
    "not_post_quantum": (
        409,
        lambda: _(
            "This host's current backup key is not a post-quantum one yet; "
            "rotate the key once every machine that writes its backups runs "
            "restate 5.1 or later"
        ),
    ),
    "host_restate": (
        409,
        lambda: _(
            "This host's restate cannot move its backups onto the post-quantum "
            "key; upgrade it to 5.5.0.1 or later"
        ),
    ),
    "no_proxy": (
        409,
        lambda: _("Moving backups onto the post-quantum key needs restate-proxy"),
    ),
    "storage_restate": (
        409,
        lambda: _(
            "The storage host's restate or restate-proxy is too old to move "
            "backups onto the post-quantum key; upgrade both to 5.5.0.1 or later"
        ),
    ),
    "busy": (409, lambda: _("A step of this move is already under way")),
    "not_checked": (
        409,
        lambda: _(
            "The undo journal can be removed only after the backups read back "
            "with the post-quantum key alone"
        ),
    ),
    "no_storage": (409, lambda: _("This backup target has no storage host")),
}


def _refused(error: rekey.RekeyRefused) -> HTTPException:
    status, text = _REFUSALS.get(error.code, (409, lambda: error.code))
    return HTTPException(status_code=status, detail=text())


def _policy_or_404(db: Session, host_id: str):
    host = _host_or_404(db, host_id)
    policy = _policy_of(db, host)
    if policy is None:
        raise HTTPException(status_code=404, detail=_("This host has no backup policy"))
    return host, policy


@router.get("/host/{host_id}/backup-rekey")
def rekey_state(host_id: str, db: Session = Depends(get_tenant_db)) -> Dict[str, Any]:
    """Where the move onto the post-quantum key is for this host."""
    _host, policy = _policy_or_404(db, host_id)
    return rekey.state(db, policy)


def _step(db: Session, host_id: str, current_user, what: str, act) -> Dict[str, Any]:
    """Run one rekey step; each route checks Manage Backups itself first, so
    the role is on the route the command inventory traces (28.18)."""
    host, policy = _policy_or_404(db, host_id)
    try:
        act(policy)
    except rekey.RekeyRefused as error:
        raise _refused(error) from error
    policy.updated_at = jobs.now()
    _audit(db, current_user, EntityType.HOST, host.id, host.fqdn, what,
           {"policy_id": str(policy.id), "key_id": rekey.target_key_id(policy)})  # fmt: skip
    db.commit()
    return rekey.state(db, policy)


@router.post("/host/{host_id}/backup-rekey/preview")
def rekey_preview(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """A dry run on the host: files, bytes and their ages left to rewrap."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    return _step(
        db, host_id, current_user, "Backup rekey previewed",
        lambda policy: rekey.preview(db, policy, current_user.userid),
    )  # fmt: skip


@router.post("/host/{host_id}/backup-rekey/start")
def rekey_start(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Rewrap every older file of the host's repository to its post-quantum
    key: the storage host's grant first, then the host's run (tick)."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)

    def act(policy) -> None:
        rekey.start(db, policy, jobs.now())
        backup_tick.configure_now(db)

    return _step(db, host_id, current_user, "Backup rekey started", act)


@router.post("/host/{host_id}/backup-rekey/drop-undo")
def rekey_drop_undo(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Remove the proxy's undo journal of the finished move: after it the
    move cannot be undone, and the old RSA-wrapped keys are gone."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    return _step(
        db, host_id, current_user, "Backup rekey undo journal removed",
        lambda policy: rekey.drop_undo(db, policy, current_user.userid),
    )  # fmt: skip
