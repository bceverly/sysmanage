# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Recovery at scale: a host's backup running somewhere else (ROADMAP 27.2).

``GET/POST /host/{id}/backups/restore-to`` -- Community: the host's whole
snapshot restored onto ANOTHER enrolled host, which keeps its own identity
and network; then the source left or shut down.  Restore Files (Shutdown
Host to shut the source down, Reboot Host to reboot the target).

``GET/POST /host/{id}/backups/rebuild`` -- Enterprise: the snapshot rebuilt
over PXE onto a machine that boots from the network: the host itself on new
or repaired hardware (``identity: keep``), or a migration to new hardware
with a name of its own (``identity: new``).  402 without the engines.

``GET /backups/recoveries`` and ``POST /backups/recoveries/{id}/cancel`` --
every recovery and where it is.

Each is held for a second approver when four-eyes approval is on (kinds
``restore_to``, ``rebuild`` and ``migrate``); a wipe of the source is held
with the request that asks for it.  Every step is audited.
"""

import json
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.backups import _audit, _host_or_404, _require, _uuid_or_404
from backend.api.backups_clone import _messages as clone_messages
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.licensing.migration_compat import missing_engine_detail
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import backup_four_eyes as four_eyes
from backend.services import backup_pxe as pxe
from backend.services import backup_recovery as recovery

# Registers every recovery module's steps (and so its four-eyes kinds' work).
import backend.services.backup_recovery_hooks  # noqa: F401  pylint: disable=unused-import
from backend.services import backup_transfer as transfer
from backend.services.audit_service import EntityType

router = APIRouter(dependencies=[Depends(JWTBearer())])

_MAC = r"^[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}$"
_NAME = r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"


def messages() -> Dict[str, str]:
    """Every refusal's words, by code (a clone's too)."""
    return {
        **clone_messages(),
        "no_target": _("That host cannot take this restore: it must be another active, "
                       "approved Linux host of the same distribution with a privileged "
                       "agent, and not the storage host"),
        "unsigned": _("This snapshot is not signed; confirm to restore it anyway"),
        "source_alive": _("This host still reports in: rebuilding it as itself on another "
                          "machine would put two live machines on one host. Shut it down "
                          "first, or migrate it with a new name"),
        "no_install_source": _("Choose an enabled Ubuntu install source for the machine "
                               "to boot"),
        "no_machine": _("Choose the machine to rebuild onto by its MAC address"),
        "mac_assigned": _("That machine already has an install assignment; remove it "
                          "first"),
        "machine_too_small": _("That machine's disks are smaller than what the snapshot "
                               "holds"),
        "no_provisioning": _("Wiping the old host needs the Enterprise provisioning "
                             "engine"),
        "not_reporting": _("The old host must still report in to be rebooted into PXE"),
        "no_wired_nic": _("The old host has no active wired network interface with an "
                          "address to boot from the network"),
        "rebuild_not_licensed": _("Rebuilds need the Enterprise backup operations and "
                                  "provisioning engines"),
    }  # fmt: skip


def _refuse(code: str, status: int = 409) -> HTTPException:
    text = messages().get(code, code)
    if status == 402:
        return HTTPException(
            status_code=402, detail=missing_engine_detail(pxe.OPS_ENGINE, text)
        )
    return HTTPException(status_code=status, detail=text)


def _source_action_roles(current_user, action: str, wipe_source_id, db, host) -> None:
    """Shutting the source down needs Shutdown Host; wiping it is Enterprise
    and refused up front when it could not be done."""
    if action == recovery.SHUTDOWN:
        _require(current_user, SecurityRoles.SHUTDOWN_HOST)
    if action == recovery.WIPE:
        _require(current_user, SecurityRoles.SHUTDOWN_HOST)
        why = pxe.wipe_refusal(db, host, wipe_source_id)
        if why:
            raise _refuse(why)


# --- restore onto another enrolled host (Community) ----------------------------


class RestoreToBody(BaseModel):
    snapshot: str = Field(min_length=1, max_length=128)
    target_host_id: str = Field(min_length=1, max_length=64)
    packages: bool = True
    reboot: bool = True
    source_action: Literal["leave", "shutdown"] = "leave"
    acknowledge_unsigned: bool = False
    # Every file of the target is replaced by the snapshot's: say so.
    acknowledge_overwrite: bool = False
    # The target keeps its own network settings, not the snapshot's.
    keep_network: bool = True


@router.get("/host/{host_id}/backups/restore-to")
def restore_to_options(
    host_id: str, db: Session = Depends(get_tenant_db)
) -> Dict[str, Any]:
    out = transfer.options(db, _host_or_404(db, host_id))
    if out.get("refusal"):
        out["refusal_text"] = messages().get(out["refusal"], out["refusal"])
    return out


def _start_transfer(
    db: Session, current_user, host, body: Dict[str, Any], approved_by=None
):
    try:
        rec = transfer.perform(
            db, current_user.userid, host, body, approved_by=approved_by
        )
    except transfer.TransferRefused as refused:
        raise _refuse(refused.code, refused.status) from refused
    _audit(
        db, current_user, EntityType.HOST, host.id, host.fqdn,
        "Restore onto another host started",
        {"recovery_id": str(rec.id), "approved_by": approved_by,
         **{k: body.get(k) for k in ("snapshot", "target_host_id", "packages", "reboot",
                                     "source_action")},
         "keep_network": transfer.keep_network(body)},
    )  # fmt: skip
    db.commit()
    return {"id": str(rec.run_id), "recovery_id": str(rec.id), "status": rec.state}


@router.post("/host/{host_id}/backups/restore-to")
def restore_to(
    host_id: str,
    body: RestoreToBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.RESTORE_FILES)
    if body.reboot:
        _require(current_user, SecurityRoles.REBOOT_HOST)
    if not body.acknowledge_overwrite:
        raise HTTPException(status_code=409, detail=_(
            "Confirm that every file of the host restored onto is replaced"))  # fmt: skip
    host = _host_or_404(db, host_id)
    _source_action_roles(current_user, body.source_action, None, db, host)
    payload = body.model_dump()
    try:
        _p, _t, _s, onto, _row = transfer.check(db, host, payload)
    except transfer.TransferRefused as refused:
        raise _refuse(refused.code, refused.status) from refused
    held = four_eyes.hold_request(
        db, current_user, host, kind=recovery.RESTORE_TO, payload=payload,
        facts={"in_place": True},
        audit_text="Restore onto another host requested; waits for a second approver",
        target={"host_id": str(onto.id), "fqdn": onto.fqdn},
    )  # fmt: skip
    if held is not None:
        return held
    return _start_transfer(db, current_user, host, payload)


# --- rebuild over PXE (Enterprise) ------------------------------------------------


class RebuildBody(BaseModel):
    snapshot: str = Field(min_length=1, max_length=128)
    install_source_id: str = Field(min_length=1, max_length=64)
    mac: str = Field(pattern=_MAC)
    identity: Literal["keep", "new"] = "keep"
    name: Optional[str] = Field(default=None, pattern=_NAME)
    source_action: Literal["leave", "shutdown", "wipe"] = "leave"
    wipe_source_id: Optional[str] = Field(default=None, max_length=64)
    # The machine keeps the network its installer gave it, not the
    # snapshot's; unset: yes, unless the host is rebuilt onto its own machine.
    keep_network: Optional[bool] = None


@router.get("/host/{host_id}/backups/rebuild")
def rebuild_options(
    host_id: str, db: Session = Depends(get_tenant_db)
) -> Dict[str, Any]:
    try:
        out = pxe.rebuild_options(db, _host_or_404(db, host_id))
    except pxe.PxeRefused as refused:
        raise _refuse("rebuild_not_licensed", refused.status) from refused
    if out.get("refusal"):
        out["refusal_text"] = messages().get(out["refusal"], out["refusal"])
    return out


def _start_rebuild(
    db: Session, current_user, host, body: Dict[str, Any], approved_by=None
):
    try:
        rec = pxe.rebuild(db, current_user.userid, host, body, approved_by=approved_by)
    except pxe.PxeRefused as refused:
        code = "rebuild_not_licensed" if refused.status == 402 else refused.code
        raise _refuse(code, refused.status) from refused
    _audit(
        db, current_user, EntityType.HOST, host.id, host.fqdn,
        "Rebuild over PXE started" if rec.kind == recovery.REBUILD
        else "Migration to new hardware started",
        {"recovery_id": str(rec.id), "approved_by": approved_by,
         **{k: body.get(k) for k in ("snapshot", "mac", "identity", "name",
                                     "install_source_id", "source_action")},
         "keep_network": pxe.keep_network(db, host, body)},
    )  # fmt: skip
    db.commit()
    return {"id": str(rec.run_id), "recovery_id": str(rec.id), "status": rec.state}


@router.post("/host/{host_id}/backups/rebuild")
def rebuild_host(
    host_id: str,
    body: RebuildBody,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.RESTORE_FILES)
    host = _host_or_404(db, host_id)
    payload = body.model_dump()
    if body.identity == "new" and not body.name:
        raise _refuse("name_taken")
    if body.identity == "keep":
        payload["source_action"] = recovery.LEAVE
    # Settled now, so an approver sees (and approves) what will be done.
    payload["keep_network"] = pxe.keep_network(db, host, payload)
    _source_action_roles(
        current_user, payload["source_action"], body.wipe_source_id, db, host
    )
    try:
        pxe.rebuild_check(db, host, payload)
    except pxe.PxeRefused as refused:
        code = "rebuild_not_licensed" if refused.status == 402 else refused.code
        raise _refuse(code, refused.status) from refused
    kind = recovery.REBUILD if body.identity == "keep" else recovery.MIGRATE
    held = four_eyes.hold_request(
        db, current_user, host, kind=kind, payload=payload, facts={},
        audit_text="Rebuild over PXE requested; waits for a second approver",
        target={"mac": body.mac.lower(), "name": body.name or host.fqdn,
                "source_action": payload["source_action"]},
    )  # fmt: skip
    if held is not None:
        return held
    return _start_rebuild(db, current_user, host, payload)


# --- every recovery ----------------------------------------------------------------


@router.get("/backups/recoveries")
def list_recoveries(
    host_id: Optional[str] = None,
    kind: Optional[str] = None,
    db: Session = Depends(get_tenant_db),
) -> Dict[str, Any]:
    key = _uuid_or_404(host_id, _("Host not found")) if host_id else None
    return {
        "recoveries": recovery.recent(db, key, kind if kind in recovery.KINDS else None)
    }


@router.post("/backups/recoveries/{recovery_id}/cancel")
def cancel_recovery(
    recovery_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
) -> Dict[str, Any]:
    _require(current_user, SecurityRoles.RESTORE_FILES)
    rec = db.get(
        models.BackupRecovery, _uuid_or_404(recovery_id, _("Recovery not found"))
    )
    if rec is None:
        raise HTTPException(status_code=404, detail=_("Recovery not found"))
    host = db.get(models.Host, rec.source_host_id)
    if not recovery.cancel(db, rec, current_user.userid):
        raise HTTPException(
            status_code=409, detail=_("This recovery has already ended")
        )
    _audit(db, current_user, EntityType.HOST, rec.source_host_id,
           host.fqdn if host else None, "Recovery canceled",
           {"recovery_id": str(rec.id), "kind": rec.kind})  # fmt: skip
    db.commit()
    return recovery.view(db, rec)


# --- approving a held request ----------------------------------------------------------


def _approved(start):
    def perform(db: Session, current_user, request, host) -> Dict[str, Any]:
        return start(db, current_user, host, json.loads(request.body),
                     approved_by=current_user.userid)  # fmt: skip

    return perform


def _refusals(what: str) -> Dict[str, Any]:
    texts = {
        "restore_to": (
            lambda: _("This restore request has expired; ask for the restore again"),
            lambda: _("A restore you asked for must be approved by someone else"),
            lambda: _("Only the person who asked for this restore can withdraw it"),
        ),
        "rebuild": (
            lambda: _("This rebuild request has expired; ask for the rebuild again"),
            lambda: _("A rebuild you asked for must be approved by someone else"),
            lambda: _("Only the person who asked for this rebuild can withdraw it"),
        ),
    }[what]
    return {"expired": texts[0], "own_request": texts[1], "not_requester": texts[2]}


four_eyes.register(recovery.RESTORE_TO, four_eyes.Kind(
    role=SecurityRoles.RESTORE_FILES, perform=_approved(_start_transfer),
    refusals=_refusals("restore_to"),
))  # fmt: skip
four_eyes.register(recovery.REBUILD, four_eyes.Kind(
    role=SecurityRoles.RESTORE_FILES, perform=_approved(_start_rebuild),
    refusals=_refusals("rebuild"),
))  # fmt: skip


def _perform_migrate(db: Session, current_user, request, host) -> Dict[str, Any]:
    """A migration to new hardware names its machine's MAC; one to a
    virtual machine names its hypervisor host."""
    body = json.loads(request.body)
    if body.get("mac"):
        return _start_rebuild(
            db, current_user, host, body, approved_by=current_user.userid
        )
    # pylint: disable-next=import-outside-toplevel
    from backend.api.backups_clone import _start

    return _start(db, current_user, host, body, approved_by=current_user.userid)


four_eyes.register(recovery.MIGRATE, four_eyes.Kind(
    role=SecurityRoles.RESTORE_FILES, perform=_perform_migrate,
    refusals=_refusals("rebuild"),
))  # fmt: skip
