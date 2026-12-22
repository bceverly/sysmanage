# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""OpenBAO unseal material escrow (ROADMAP 28.5, Bryan 2026-12-22).

``GET  /openbao/unseal-escrow``          whether the unseal material the
                                          operator confirmed saving is the
                                          current one (``openbao_escrow``)
``POST /openbao/unseal-escrow/confirm``   "I have saved the current unseal
                                          material": records its fingerprint

Mounted under the OpenBAO router (``/api/v1/openbao/...``).  Reading it needs
a role that manages OpenBAO (Start Vault, Stop Vault) or the backups (Manage
Backups: the Backups page warns too); confirming needs Start Vault or Stop
Vault.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session, sessionmaker

from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence import db as db_module
from backend.security.roles import SecurityRoles
from backend.services import openbao_escrow

router = APIRouter()

_MANAGE_OPENBAO = [SecurityRoles.START_VAULT, SecurityRoles.STOP_VAULT]


def _main_session() -> Session:
    """The bootstrap database: there is one OpenBAO per server."""
    return sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )()


@router.get("/openbao/unseal-escrow", dependencies=[Depends(JWTBearer())])
def get_unseal_escrow(current_user=Depends(require_authenticated_user)):
    """Whether the operator's saved copy of the unseal material is current."""
    if not current_user.has_any_role(_MANAGE_OPENBAO + [SecurityRoles.MANAGE_BACKUPS]):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: %s role required")
            % SecurityRoles.START_VAULT.value,
        )
    with _main_session() as session:
        return openbao_escrow.status(session)


@router.post("/openbao/unseal-escrow/confirm", dependencies=[Depends(JWTBearer())])
def confirm_unseal_escrow(current_user=Depends(require_authenticated_user)):
    """Record that the current unseal material is saved somewhere safe."""
    if not current_user.has_any_role(_MANAGE_OPENBAO):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: %s role required")
            % SecurityRoles.START_VAULT.value,
        )
    with _main_session() as session:
        try:
            return openbao_escrow.confirm(session, current_user)
        except openbao_escrow.FingerprintUnknown as error:
            raise HTTPException(
                status_code=409,
                detail=_(
                    "SysManage cannot read the fingerprint of OpenBAO's unseal "
                    "material on this server, so there is nothing to confirm."
                ),
            ) from error
