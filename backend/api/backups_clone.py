# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Clone a host's snapshot to a virtual machine (ROADMAP 27.2, Enterprise).

``GET /host/{id}/backups/clone`` -- what the dialog offers (snapshots,
hypervisor hosts, defaults) or why nothing can be cloned;
``POST /host/{id}/backups/clone`` -- clone one snapshot to a new VM on the
hypervisor host picked.  The new VM enrolls as a NEW host; the source is
never touched.  Held for a second approver (kind ``clone``) when four-eyes
approval is on; 402 without the Enterprise engines.
"""

from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.backups import _audit, _host_or_404, _require
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.licensing.migration_compat import missing_engine_detail
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import backup_clone as clones
from backend.services import backup_four_eyes as four_eyes
from backend.services.audit_service import EntityType

router = APIRouter(dependencies=[Depends(JWTBearer())])

_NAME = r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
_NETWORK = r"^(?:bridge:)?[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$"


class CloneBody(BaseModel):
    snapshot: str = Field(min_length=1, max_length=128)
    hypervisor_host_id: str = Field(min_length=1, max_length=64)
    name: str = Field(pattern=_NAME)
    memory_mib: Optional[int] = Field(default=None, ge=1024, le=1048576)
    vcpus: Optional[int] = Field(default=None, ge=1, le=256)
    network: Optional[str] = Field(default=None, pattern=_NETWORK)
    iso_url: Optional[str] = Field(default=None, max_length=500)
    # What is done to this host once the copy has reported in (27.2).
    source_action: Literal["leave", "shutdown", "wipe"] = "leave"
    wipe_source_id: Optional[str] = Field(default=None, max_length=64)
    # Migrate: a fresh capture of the live host first, then its clone.
    fresh_capture: bool = False
    # The copy keeps the network its installer gave it, not the snapshot's.
    keep_network: bool = True
    # A snapshot that is not signed is cloned only when the operator says so,
    # as a restore asks (28.2 review).
    acknowledge_unsigned: bool = False


def _messages() -> Dict[str, str]:
    return {
        "not_licensed": _("Cloning to a virtual machine needs the Enterprise backup "
                          "operations and virtualization engines"),
        "not_backed_up": _("This host is not backed up to a storage host"),
        "storage_not_ready": _("The storage host has not taken this host's backup "
                               "settings yet"),
        "not_ubuntu": _("Only an Ubuntu host's snapshot can be cloned to a virtual "
                        "machine for now"),
        "not_x86_64": _("Only an x86_64 host's snapshot can be cloned to a virtual "
                        "machine for now"),
        "escrow_keyed": _("This host's backups are encrypted to the escrow key, which "
                          "SysManage never holds: it cannot read them to clone"),
        "tenant_keyed": _("This host's backups are encrypted to your organization's "
                          "own backup key, which SysManage never holds: it cannot read "
                          "them to clone"),
        "no_proxy": _("The host's backup target must serve restate-proxy: the new "
                      "VM's installer reads the snapshot through it"),
        "storage_restate": _("The storage host's restate cannot make a virtual machine "
                             "from a snapshot; upgrade restate to 3.5.0.2 or later"),
        "no_snapshot": _("That snapshot is not one this host's repository holds"),
        "post_quantum": _("That snapshot is sealed to a post-quantum key, which the "
                          "installer a clone boots cannot read yet: clone a snapshot "
                          "taken before the host's key became a post-quantum one"),
        "no_hypervisor": _("That host cannot take a KVM virtual machine now"),
        "name_taken": _("A host or virtual machine of that name already exists"),
        "unsigned": _("This snapshot is not signed; confirm to clone it anyway"),
    }  # fmt: skip


def _refuse(refused: clones.CloneRefused) -> HTTPException:
    message = _messages().get(refused.code, refused.code)
    if refused.status == 402:
        return HTTPException(
            status_code=402, detail=missing_engine_detail(clones.OPS_ENGINE, message)
        )
    return HTTPException(status_code=refused.status, detail=message)


@router.get("/host/{host_id}/backups/clone")
def clone_options(host_id: str, db: Session = Depends(get_tenant_db)) -> Dict[str, Any]:
    host = _host_or_404(db, host_id)
    try:
        out = clones.options(db, host)
    except clones.CloneRefused as refused:
        raise _refuse(refused) from refused
    if out.get("refusal"):
        out["refusal_text"] = _messages().get(out["refusal"], out["refusal"])
    return out


def _start(db: Session, current_user, host, body: Dict[str, Any], approved_by=None):
    if body.get("fresh_capture"):
        return _start_migrate(db, current_user, host, body, approved_by)
    try:
        run = clones.perform(
            db, current_user.userid, host, body, approved_by=approved_by
        )
    except clones.CloneRefused as refused:
        raise _refuse(refused) from refused
    _audit(
        db, current_user, EntityType.HOST, host.id, host.fqdn,
        "Clone to a virtual machine started",
        {"run_id": str(run.id), "approved_by": approved_by,
         **{k: body.get(k) for k in ("snapshot", "name", "hypervisor_host_id",
                                     "memory_mib", "vcpus", "network")},
         "keep_network": clones.keep_network(body)},
    )  # fmt: skip
    db.commit()
    return {"id": str(run.id), "status": run.status, "name": body["name"]}


def _start_migrate(
    db: Session, current_user, host, body: Dict[str, Any], approved_by=None
):
    try:
        rec = clones.migrate(
            db, current_user.userid, host, body, approved_by=approved_by
        )
    except clones.CloneRefused as refused:
        raise _refuse(refused) from refused
    _audit(
        db, current_user, EntityType.HOST, host.id, host.fqdn,
        "Migration to a virtual machine started",
        {"recovery_id": str(rec.id), "approved_by": approved_by,
         **{k: body.get(k) for k in ("name", "hypervisor_host_id", "source_action")},
         "keep_network": clones.keep_network(body)},
    )  # fmt: skip
    db.commit()
    return {"id": str(rec.id), "recovery_id": str(rec.id), "status": rec.state,
            "name": body["name"]}  # fmt: skip


@router.post("/host/{host_id}/backups/clone")
def clone_host(
    host_id: str,
    body: CloneBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.RESTORE_FILES)
    _require(current_user, SecurityRoles.CREATE_CHILD_HOST)
    host = _host_or_404(db, host_id)
    payload = body.model_dump()
    # pylint: disable-next=import-outside-toplevel
    from backend.api.backups_recovery import _source_action_roles

    _source_action_roles(
        current_user, body.source_action, body.wipe_source_id, db, host
    )
    try:
        _policy, _target, _storage, hypervisor = clones.check(db, host, payload)
        clones.refuse_unsigned(db, host, payload)
    except clones.CloneRefused as refused:
        raise _refuse(refused) from refused
    held = four_eyes.hold_request(
        db, current_user, host, kind="migrate" if body.fresh_capture else clones.KIND,
        payload=payload, facts={},
        audit_text="Clone to a virtual machine requested; waits for a second approver",
        target={"hypervisor_host_id": str(hypervisor.id), "fqdn": hypervisor.fqdn,
                "name": body.name, "source_action": body.source_action},
    )  # fmt: skip
    if held is not None:
        return held
    return _start(db, current_user, host, payload)


def _perform_clone(db: Session, current_user, request, host) -> Dict[str, Any]:
    """Approving a held clone: exactly the clone asked for, checked again."""
    import json  # pylint: disable=import-outside-toplevel

    return _start(db, current_user, host, json.loads(request.body),
                  approved_by=current_user.userid)  # fmt: skip


four_eyes.register(
    clones.KIND,
    four_eyes.Kind(
        role=SecurityRoles.RESTORE_FILES,
        perform=_perform_clone,
        refusals={
            "expired": lambda: _("This clone request has expired; ask for the clone again"),
            "not_pending": lambda: _("This clone request has already been decided"),
            "own_request": lambda: _("A clone you asked for must be approved by someone else"),
            "not_requester": lambda: _("Only the person who asked for this clone can "
                                       "withdraw it"),
        },  # fmt: skip
    ),
)
