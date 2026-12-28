# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Moving a host's existing backups onto its post-quantum key (ROADMAP
28.18, Pro+ backup_engine; see services/backup_rekey.py).

``GET /host/{id}/backup-rekey`` -- where the flow is;
``POST /host/{id}/backup-rekey/preview`` -- a dry run (what is left, how old);
``POST /host/{id}/backup-rekey/start`` -- rewrap every older file (again
after a failed or partial run: it resumes); body ``{"confirm_offsite_cost":
true}`` when the repository is in an off-site cloud copy (its estimate is
in the GET);
``POST /host/{id}/backup-rekey/offsite-full`` -- after the read-back, a new
full of the repository's dataset in the cloud copy (its cost is in the GET);
``POST /host/{id}/backup-rekey/drop-undo`` -- remove the proxy's undo
journal (the old RSA-wrapped session keys) once the repository read back
with the post-quantum key alone;
``POST /host/{id}/backup-rekey/replica/{replica_id}`` -- after the read-back,
bring an off-site copy onto the post-quantum key (restate 6.0.0.10, see
services/backup_rekey_replica.py; no engine needed).  The GET and each POST
need Manage Backups; each POST is audited.
"""

from typing import Any, Callable, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.api.backups import _audit, _host_or_404, _policy_of, _require
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.licensing.migration_compat import missing_engine_detail
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import backup_jobs as jobs
from backend.services import backup_rekey as rekey
from backend.services import backup_rekey_offsite as rekey_offsite
from backend.services import backup_rekey_replica as rekey_replica
from backend.services import backup_replicas as replicas
from backend.services import backup_tenant_rewrap as rewrap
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
    "offsite_cost": (
        409,
        lambda: _(
            "This host's backups are in an off-site cloud copy: confirm what "
            "moving them costs there before starting"
        ),
    ),
}

_FULL_REFUSALS: Dict[str, Tuple[int, Callable[[], str]]] = {
    "not_checked": (
        409,
        lambda: _(
            "A new off-site full can be asked for only after the backups read "
            "back with the post-quantum key alone"
        ),
    ),
    "no_cloud_copy": (
        409,
        lambda: _("No off-site cloud copy sends this host's backups"),
    ),
    "no_engine": (
        402,
        lambda: missing_engine_detail(
            "backup_engine",
            _("Setting up and running the off-site cloud copy needs Professional+; "
              "restoring from it and exporting its keys do not"),  # fmt: skip
        ),
    ),
    "busy": (409, lambda: _("A new off-site full is already on its way")),
}


_REPLICA_REFUSALS: Dict[str, Tuple[int, Callable[[], str]]] = {
    "not_rekeyed": (
        409,
        lambda: _(
            "The off-site copy can be brought across only after the backups "
            "read back with the post-quantum key alone"
        ),
    ),
    "source_restate": (
        409,
        lambda: _(
            "The storage host's restate cannot bring an off-site copy across; "
            "upgrade it to 6.0.0.10 or later"
        ),
    ),
    "replica_restate": (
        409,
        lambda: _(
            "The off-site storage host's restate or restate-proxy cannot take "
            "the rekey; upgrade both to 6.0.0.10 or later"
        ),
    ),
    "replica_rewrap": (
        409,
        lambda: _(
            "The off-site storage host's restate or restate-proxy cannot move "
            "files from one post-quantum key to another; upgrade both to "
            "%(version)s or later"
        )
        % {"version": rewrap.RESTATE_REWRAP_VERSION},
    ),
    "no_proxy": (
        409,
        lambda: _("Bringing an off-site copy across needs restate-proxy"),
    ),
    "not_ready": (409, lambda: _("The off-site copy is not set up yet")),
    "busy": (409, lambda: _("The off-site copy is already being brought across")),
    "across": (
        409,
        lambda: _(
            "This off-site copy can be brought across, which sends only each "
            "file's new header: do that instead of copying it all again"
        ),
    ),
}


class StartBody(BaseModel):
    """``confirm_offsite_cost``: the administrator saw what the move costs in
    the off-site cloud copy."""

    confirm_offsite_cost: bool = False


class FollowUpBody(BaseModel):
    """``confirm_cost``: the administrator saw what the follow-up costs (its
    estimate is in the GET); ``fresh``: copy the replica again into a new
    directory instead of bringing it across (when it cannot be)."""

    confirm_cost: bool = False
    fresh: bool = False


def _need_cost_confirmed(body: Optional[FollowUpBody]) -> None:
    if body is None or not body.confirm_cost:
        raise HTTPException(
            status_code=409,
            detail=_("Confirm what this costs first: the estimate is shown with it"),
        )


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
def rekey_state(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """Where the move onto the post-quantum key is for this host, with what
    it costs in the off-site cloud copy.  Manage Backups, like every other
    rekey route: the view leads straight to them."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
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
    body: Optional[StartBody] = None,
) -> Dict[str, Any]:
    """Rewrap every older file of the host's repository to its post-quantum
    key: the storage host's grant first, then the host's run (tick)."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    ack = bool(body and body.confirm_offsite_cost)

    def act(policy) -> None:
        rekey.start(db, policy, jobs.now(), offsite_ack=ack)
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


@router.post("/host/{host_id}/backup-rekey/offsite-full")
def rekey_offsite_full(
    host_id: str,
    body: Optional[FollowUpBody] = None,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """After the move: a new full of the repository's dataset in the
    off-site cloud copy, so its newest restore points hold no older
    wrapping (the cost is in the GET; older streams stay until their
    retention ends)."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    host, policy = _policy_or_404(db, host_id)
    _need_cost_confirmed(body)
    try:
        rekey_offsite.request_full(db, policy, jobs.now())
    except rekey_offsite.OffsiteFullRefused as error:
        status, text = _FULL_REFUSALS.get(error.code, (409, lambda: error.code))
        raise HTTPException(status_code=status, detail=text()) from error
    policy.updated_at = jobs.now()
    _audit(db, current_user, EntityType.HOST, host.id, host.fqdn,
           "Backup rekey off-site full requested",
           {"policy_id": str(policy.id), "key_id": rekey.target_key_id(policy),
            "cost_confirmed": True})  # fmt: skip
    db.commit()
    return rekey.state(db, policy)


@router.post("/host/{host_id}/backup-rekey/replica/{replica_id}")
def rekey_replica_across(
    host_id: str,
    replica_id: str,
    body: Optional[FollowUpBody] = None,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    """After the move: bring an off-site copy onto the post-quantum key
    (its grant takes the rekey, each snapshot is copied again, anything its
    proxy staged is put in place, then a du and a check confirm it)."""
    _require(current_user, SecurityRoles.MANAGE_BACKUPS)
    host, policy = _policy_or_404(db, host_id)
    row = next(
        (r for r in replicas.rows(db, policy) if str(r.id) == str(replica_id)), None
    )
    if row is None:
        raise HTTPException(status_code=404, detail=_("No such off-site copy"))
    _need_cost_confirmed(body)
    fresh = bool(body and body.fresh)
    try:
        if fresh:
            rekey_replica.fresh_copy(db, policy, row, jobs.now())
        else:
            rekey_replica.request(db, policy, row, jobs.now())
    except rekey_replica.RewrapRefused as error:
        status, text = _REPLICA_REFUSALS.get(error.code, (409, lambda: error.code))
        raise HTTPException(status_code=status, detail=text()) from error
    _audit(db, current_user, EntityType.HOST, host.id, host.fqdn,
           "Backup rekey off-site copy started afresh" if fresh
           else "Backup rekey off-site copy brought across",
           {"policy_id": str(policy.id), "replica_id": str(row.id),
            "key_id": rekey.target_key_id(policy), "cost_confirmed": True,
            "fresh": fresh, "cost": rekey_replica.cost(policy, row)})  # fmt: skip
    db.commit()
    return rekey.state(db, policy)
