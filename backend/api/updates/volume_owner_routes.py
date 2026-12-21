# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A Mac's volume owner password (2026-12-20).

``GET    /hosts/{host_id}/volume-owner`` -- whether one is set (account,
who set it and when, when it was last sent), whether this host needs one,
and why it could not be sent now; never the password.
``PUT    /hosts/{host_id}/volume-owner`` -- set or replace it.
``DELETE /hosts/{host_id}/volume-owner`` -- remove it.

Setting and removing need "Manage Volume Owner Passwords"; reading needs
"View Host Details".  Each change is audited, without the password
(services/volume_owner_credentials.py keeps it in OpenBAO).
"""

import logging
from typing import Any, Dict

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend.api.child_host_utils import load_user_on_main
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.persistence import models
from backend.persistence.partitions import request_sessionmaker
from backend.security.roles import SecurityRoles
from backend.services import volume_owner_credentials as credentials
from backend.services.audit_service import ActionType, AuditService, EntityType, Result

logger = logging.getLogger(__name__)
router = APIRouter()


class VolumeOwnerSet(BaseModel):
    """The volume owner's account name and password.  ``repr=False`` keeps
    the password out of any representation of the request."""

    username: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=1024, repr=False)


def _user_with(current_user: str, role):
    user = load_user_on_main(current_user)
    if not user.has_role(role):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: %s role required") % role.value,
        )
    return user


def _host(session, host_id: str):
    try:
        host = session.query(models.Host).filter(models.Host.id == host_id).first()
    except Exception as error:  # not a uuid
        session.rollback()
        raise HTTPException(status_code=404, detail=_("Host not found")) from error
    if host is None:
        raise HTTPException(status_code=404, detail=_("Host not found"))
    return host


def _answer(session, host) -> Dict[str, Any]:
    answer = credentials.status(session, host.id)
    answer["needed"] = credentials.applies_to(host)
    answer["key_problem"] = credentials.key_problem(host)
    return answer


def _audit(session, user, current_user: str, host, description: str, details):
    AuditService.log(
        db=session,
        action_type=ActionType.UPDATE,
        entity_type=EntityType.HOST,
        description=description,
        result=Result.SUCCESS,
        user_id=user.id,
        username=current_user,
        entity_id=str(host.id),
        entity_name=host.fqdn,
        details=details,
    )


@router.get("/hosts/{host_id}/volume-owner", dependencies=[Depends(JWTBearer())])
def get_volume_owner(host_id: str, current_user: str = Depends(get_current_user)):
    """Whether this host has a volume owner password set; never the password."""
    _user_with(current_user, SecurityRoles.VIEW_HOST_DETAILS)
    with request_sessionmaker()() as session:
        return _answer(session, _host(session, host_id))


@router.put("/hosts/{host_id}/volume-owner", dependencies=[Depends(JWTBearer())])
def set_volume_owner(
    host_id: str,
    body: VolumeOwnerSet,
    current_user: str = Depends(get_current_user),
):
    """Set or replace the host's volume owner password (kept in OpenBAO)."""
    user = _user_with(current_user, SecurityRoles.MANAGE_VOLUME_OWNER_PASSWORDS)
    with request_sessionmaker()() as session:
        host = _host(session, host_id)
        if not credentials.applies_to(host):
            raise HTTPException(
                status_code=409,
                detail=_("Only an Apple Silicon Mac needs a volume owner password"),
            )
        replacing = credentials.row_for(session, host.id) is not None
        try:
            stored = credentials.store(
                session, host, body.username, body.password, current_user
            )
        except credentials.CredentialRefused as refused:
            raise HTTPException(
                status_code=refused.status, detail=str(refused)
            ) from refused
        username = stored["row"].username
        session.commit()
        credentials.delete_entry(stored["replaced"])
        _audit(
            session,
            user,
            current_user,
            host,
            (
                _(
                    "Replaced the volume owner password of host %(host)s (account %(account)s)"
                )
                if replacing
                else _(
                    "Set the volume owner password of host %(host)s (account %(account)s)"
                )
            )
            % {"host": host.fqdn, "account": username},
            {"volume_owner_account": username, "replaced": replacing},
        )
        return _answer(session, host)


@router.delete("/hosts/{host_id}/volume-owner", dependencies=[Depends(JWTBearer())])
def clear_volume_owner(host_id: str, current_user: str = Depends(get_current_user)):
    """Remove the host's volume owner password from OpenBAO."""
    user = _user_with(current_user, SecurityRoles.MANAGE_VOLUME_OWNER_PASSWORDS)
    with request_sessionmaker()() as session:
        host = _host(session, host_id)
        row = credentials.row_for(session, host.id)
        if row is None:
            raise HTTPException(
                status_code=404, detail=_("This host has no volume owner password set")
            )
        username = row.username
        path = credentials.clear(session, host.id)
        session.commit()
        removed = credentials.delete_entry(path)
        _audit(
            session,
            user,
            current_user,
            host,
            _(
                "Removed the volume owner password of host %(host)s (account %(account)s)"
            )
            % {"host": host.fqdn, "account": username},
            {"volume_owner_account": username, "vault_deleted": removed},
        )
        return _answer(session, host)
