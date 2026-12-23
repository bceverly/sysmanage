# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Passkey policy and the sign-in factor report, for administrators.

Routes:

  GET  /api/settings/passkeys
      The phishing-resistant MFA requirement (scope, grace period, since
      when), the server's passwordless policy and, in multi-tenant mode with
      a tenant selected, that tenant's own passwordless policy; plus whether
      this server's address allows passkeys at all.

  PUT  /api/settings/passkeys
      Change them (needs Edit User Security Roles).  Widening the
      requirement (off -> administrators -> everyone) restarts the grace
      period from now, so nobody is locked out the moment it is switched on.

  GET  /api/settings/sign-in-factors
      Who has which factor: password, authenticator app (and backup codes
      left), passkeys, passwordless sign-in, single sign-on; whether the
      phishing-resistant requirement covers them and by when.

  POST /api/settings/sign-in-factors/{user_id}/reset
      Account recovery: remove a user's passkeys and authenticator app (and
      every backup code, including those issued with a passkey), end their sessions and restart their grace period, so
      they can sign in with the password and set up new factors.  Needs
      Edit User Security Roles.
"""

import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.api_keys import forbid_api_key_auth
from backend.api.auth_mfa import _audit, _get_user_or_404, _user_has_role
from backend.api.passkeys import environment
from backend.auth import session_state
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.config import config
from backend.i18n import _
from backend.persistence import models
from backend.persistence.db import get_db
from backend.persistence.tenant_context import get_active_tenant
from backend.security.roles import SecurityRoles
from backend.services import (
    mfa_service,
    passkey_backup_codes,
    passkey_policy,
    passkey_service,
)

router = APIRouter()

_SCOPE_RANK = {
    passkey_policy.SCOPE_OFF: 0,
    passkey_policy.SCOPE_ADMINS: 1,
    passkey_policy.SCOPE_EVERYONE: 2,
}
_INHERIT = "inherit"


class PasskeySettingsRequest(BaseModel):
    phishing_resistant_scope: Optional[str] = Field(None, max_length=16)
    phishing_resistant_grace_days: Optional[int] = Field(None, ge=0, le=365)
    passwordless_policy: Optional[str] = Field(None, max_length=16)
    # Multi-tenant only, for the tenant selected in the session:
    # "allowed" / "required" / "forbidden", or "inherit" to follow the server.
    tenant_passwordless_policy: Optional[str] = Field(None, max_length=16)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _require_role(db: Session, current_user: str, role: SecurityRoles):
    user = _get_user_or_404(db, current_user)
    if not _user_has_role(db, user, role):
        raise HTTPException(
            status_code=403,
            detail=_("Editing MFA settings requires admin privileges."),
        )
    return user


def _active_tenant() -> Optional[str]:
    if not config.is_multitenancy_enabled():
        return None
    tenant = get_active_tenant()
    return str(tenant) if tenant else None


def _settings_body(db: Session) -> dict:
    settings = mfa_service.get_settings(db)
    tenant = _active_tenant()
    body = {
        "phishing_resistant_scope": settings.phishing_resistant_scope or "off",
        "phishing_resistant_grace_days": settings.phishing_resistant_grace_days,
        "phishing_resistant_since": (
            settings.phishing_resistant_since.isoformat()
            if settings.phishing_resistant_since
            else None
        ),
        "passwordless_policy": settings.passwordless_policy or "allowed",
        "tenant_id": tenant,
        "tenant_passwordless_policy": (
            passkey_policy.tenant_policy(tenant) or _INHERIT if tenant else None
        ),
        "environment": environment(),
    }
    return body


@router.get("/api/settings/passkeys", dependencies=[Depends(JWTBearer())])
def get_passkey_settings(
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),  # pylint: disable=unused-argument
):
    """The passkey policy (readable by any signed-in user, like the MFA
    settings, so the Profile page can explain it)."""
    return _settings_body(db)


def _bad_value() -> HTTPException:
    return HTTPException(status_code=400, detail=_("Invalid setting value."))


def _apply_scope(settings, request: PasskeySettingsRequest) -> None:
    scope = request.phishing_resistant_scope
    if scope is None:
        return
    scope = scope.lower()
    if scope not in passkey_policy.SCOPES:
        raise _bad_value()
    before = _SCOPE_RANK.get(settings.phishing_resistant_scope or "off", 0)
    if scope == passkey_policy.SCOPE_OFF:
        settings.phishing_resistant_since = None
    elif _SCOPE_RANK[scope] > before:
        # Wider than before: the grace period starts now for everyone.
        settings.phishing_resistant_since = _now()
    settings.phishing_resistant_scope = scope


def _apply_tenant_policy(request: PasskeySettingsRequest) -> None:
    value = request.tenant_passwordless_policy
    if value is None:
        return
    tenant = _active_tenant()
    if tenant is None:
        raise _bad_value()
    value = value.lower()
    if value != _INHERIT and value not in passkey_policy.POLICIES:
        raise _bad_value()
    from backend.config import (  # noqa: PLC0415  pylint: disable=import-outside-toplevel
        settings_service,
    )

    settings_service.set_tenant_setting(
        tenant,
        passkey_policy.TENANT_PASSWORDLESS_KEY,
        None if value == _INHERIT else value,
    )


@router.put(
    "/api/settings/passkeys",
    dependencies=[Depends(JWTBearer()), Depends(forbid_api_key_auth)],
)
def update_passkey_settings(
    request: PasskeySettingsRequest = Body(...),
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Change the passkey policy (admin)."""
    user = _require_role(db, current_user, SecurityRoles.EDIT_USER_SECURITY_ROLES)
    settings = mfa_service.get_settings(db)
    if settings not in db:
        db.add(settings)
    policy = request.passwordless_policy
    if policy is not None and policy.lower() not in passkey_policy.POLICIES:
        raise _bad_value()
    _apply_scope(settings, request)
    if request.phishing_resistant_grace_days is not None:
        settings.phishing_resistant_grace_days = request.phishing_resistant_grace_days
    if policy is not None:
        settings.passwordless_policy = policy.lower()
    _apply_tenant_policy(request)
    settings.updated_by = user.id
    db.commit()
    _audit(
        db,
        user,
        "Passkey policy updated",
        success=True,
        details=request.model_dump(exclude_none=True),
    )
    return _settings_body(db)


def _factor_row(db: Session, settings, person: models.User) -> dict:
    enrollment = mfa_service.get_enrollment(db, person.id)
    passkeys = passkey_service.active_passkeys(db, person.id)
    due = passkey_policy.user_deadline(db, settings, person)
    in_scope = passkey_policy.in_scope(settings, person)
    return {
        "user_id": str(person.id),
        "userid": person.userid,
        "is_admin": bool(person.is_admin),
        "active": bool(person.active),
        "single_sign_on": bool(getattr(person, "external_idp_provider_id", None)),
        "password": bool(person.hashed_password),
        "authenticator_app": enrollment is not None,
        "backup_codes_left": passkey_backup_codes.remaining(db, person.id),
        "passkeys": len(passkeys),
        "passwordless": bool(passkeys)
        and passkey_policy.passwordless_enabled(db, settings, person),
        "phishing_resistant_required": in_scope,
        "phishing_resistant_deadline": due.isoformat() if due else None,
        "phishing_resistant_ok": bool(passkeys) or not in_scope,
    }


@router.get(
    "/api/settings/sign-in-factors",
    dependencies=[Depends(JWTBearer())],
)
def sign_in_factors(
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Every user's sign-in factors (admin)."""
    _require_role(db, current_user, SecurityRoles.VIEW_USER_SECURITY_ROLES)
    settings = mfa_service.get_settings(db)
    people = db.query(models.User).order_by(models.User.userid).all()
    rows = [_factor_row(db, settings, person) for person in people]
    return {
        "users": rows,
        "phishing_resistant_scope": settings.phishing_resistant_scope or "off",
    }


@router.post(
    "/api/settings/sign-in-factors/{user_id}/reset",
    dependencies=[Depends(JWTBearer()), Depends(forbid_api_key_auth)],
)
def reset_sign_in_factors(
    user_id: str,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Remove a user's passkeys and authenticator app (account recovery)."""
    admin = _require_role(db, current_user, SecurityRoles.EDIT_USER_SECURITY_ROLES)
    try:
        key = uuid.UUID(str(user_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=_("User not found")) from exc
    person = db.query(models.User).filter(models.User.id == key).first()
    if person is None:
        raise HTTPException(status_code=404, detail=_("User not found"))
    removed = (
        db.query(models.UserPasskey)
        .filter(models.UserPasskey.user_id == person.id)
        .delete(synchronize_session=False)
    )
    enrollment = mfa_service.get_enrollment(db, person.id)
    if enrollment is not None:
        db.delete(enrollment)
    passkey_policy.restart_grace(db, person.id)
    passkey_backup_codes.clear(db, person.id)
    session_state.revoke_user_sessions(person)
    db.commit()
    _audit(
        db,
        admin,
        f"Sign-in factors reset for {person.userid}",
        success=True,
        details={
            "target_user_id": str(person.id),
            "passkeys_removed": int(removed or 0),
            "authenticator_removed": enrollment is not None,
        },
    )
    return {
        "passkeys_removed": int(removed or 0),
        "authenticator_removed": enrollment is not None,
    }
