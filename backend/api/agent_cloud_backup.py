# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The storage host's agent asks for what an iCloud job needs (24.12).

``POST /api/agent/cloud-backup-secret`` -- the Apple ID password, for ONE
run, once, at the moment icloudpd prompts for it; since 27.5 also the
app-specific password (vdirsyncer) or Drive's rclone configuration key, each
only to a run of the kind that uses it.  ``POST
/api/agent/cloud-backup-code`` -- the two-factor code an operator typed, or
``{"code": null}`` while nobody has yet (the agent asks again).

The agent authenticates exactly as it does for ``/api/agent/poll``: its
connection token, and its host token in ``X-Host-Token``.  The answer comes
back in the response and nowhere else -- not the message queue, not the
database, not a log (``Cache-Control: no-store``).  Every password release is
audited (``cloud_backup_secrets`` decides whether it may happen).
"""

from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.agent_poll import (
    _authenticated_host_id,
    _host_session,
    _verify_host,
    refuse_plain_if_required,
)
from backend.persistence.db import get_db
from backend.services import cloud_backup_secrets as secrets
from backend.services.audit_service import ActionType, AuditService, EntityType

router = APIRouter()

_NO_STORE = {"Cache-Control": "no-store"}
_RELEASED = {
    "password": "iCloud password released to the storage host",
    "app_password": "iCloud app-specific password released to the storage host",
    "drive_key": "iCloud Drive configuration key released to the storage host",
}


class RunRequest(BaseModel):
    host_id: str = Field(min_length=1, max_length=64)
    run_id: str = Field(min_length=1, max_length=64)


class SecretRequest(RunRequest):
    # 27.5: which one -- the Apple ID password (Photos, a Drive sign-in), the
    # app-specific password (Contacts, Calendars) or Drive's configuration
    # key.  An agent older than 27.5 sends none: the Apple ID password.
    secret: str = Field(
        default="password", pattern="^(password|app_password|drive_key)$"
    )


def _audit(db: Session, host_id: str, run_id: str, description: str) -> None:
    AuditService.log(
        db=db,
        user_id=None,
        username="agent",
        action_type=ActionType.UPDATE,
        entity_type=EntityType.HOST,
        entity_id=host_id,
        entity_name=None,
        description=description,
        details={"run_id": run_id},
        commit=False,
    )


# Agent route: the connection token (_authenticated_host_id) and the host's
# own token (_verify_host) authenticate it; no user login exists here.
# nosemgrep: sysmanage-route-without-auth -- agent tokens checked in the handler
@router.post("/agent/cloud-backup-secret")
def agent_cloud_backup_secret(
    request: Request,
    payload: SecretRequest,
    authorization: Optional[str] = Header(default=None),
    x_host_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """One secret for this host's own pending run, once."""
    refuse_plain_if_required()  # sealed by agent_poll_sealed.py
    which = getattr(payload, "secret", "password")
    host_id = _authenticated_host_id(request, payload, authorization)
    host_db = _host_session(host_id, db)
    try:
        _verify_host(host_db, host_id, x_host_token, request)
        try:
            password = secrets.release_secret(host_db, host_id, payload.run_id, which)
        except secrets.SecretRefused as refused:
            raise HTTPException(
                status_code=refused.status, detail=str(refused)
            ) from refused
        _audit(host_db, host_id, payload.run_id,
               _RELEASED.get(which, _RELEASED["password"]))  # fmt: skip
        host_db.commit()
    finally:
        if host_db is not db:
            host_db.close()
    return JSONResponse({"password": password}, headers=_NO_STORE)


# Agent route: the connection token (_authenticated_host_id) and the host's
# own token (_verify_host) authenticate it; no user login exists here.
# nosemgrep: sysmanage-route-without-auth -- agent tokens checked in the handler
@router.post("/agent/cloud-backup-code")
def agent_cloud_backup_code(
    request: Request,
    payload: RunRequest,
    authorization: Optional[str] = Header(default=None),
    x_host_token: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """The operator's two-factor code for this host's waiting sign-in."""
    refuse_plain_if_required()  # sealed by agent_poll_sealed.py
    host_id = _authenticated_host_id(request, payload, authorization)
    host_db = _host_session(host_id, db)
    try:
        _verify_host(host_db, host_id, x_host_token, request)
        try:
            code = secrets.release_code(host_db, host_id, payload.run_id)
        except secrets.SecretRefused as refused:
            host_db.commit()  # keep "waiting since" for the next ask
            raise HTTPException(
                status_code=refused.status, detail=str(refused)
            ) from refused
        if code is not None:
            _audit(host_db, host_id, payload.run_id,
                   "iCloud two-factor code released to the storage host")  # fmt: skip
        host_db.commit()
    finally:
        if host_db is not db:
            host_db.close()
    return JSONResponse({"code": code}, headers=_NO_STORE)
