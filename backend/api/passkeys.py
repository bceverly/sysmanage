# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Passkeys on the Profile page: register, list, rename, remove.

Routes (all for the signed-in user, never with an API key):

  GET  /api/auth/passkeys
      The user's passkeys (name, created, last used), whether this server
      can use passkeys at all (a secure context with a host name), the
      passwordless setting and whether the phishing-resistant requirement
      covers the user.

  POST /api/auth/passkeys/register/options
      Confirm the account password (or a code from the authenticator app
      or a backup code) and get the options for
      ``navigator.credentials.create``.  A passkey can sign in, so adding
      one needs the same proof as replacing the authenticator app.

  POST /api/auth/passkeys/register/verify
      The browser's answer and the passkey's name; stores the passkey.

  PUT  /api/auth/passkeys/{passkey_id}
      Rename.

  POST /api/auth/passkeys/{passkey_id}/remove
      Remove, with the password or another factor.

  PUT  /api/auth/passkey-preferences
      Turn passwordless sign-in on or off for the account (when the policy
      lets the user choose).

  POST /api/auth/passkeys/backup-codes/regenerate
      A new set of backup codes for a passkey user without an authenticator
      app (whose codes come with the app), with the password or a backup
      code.  The first passkey's registration issues the first set.
"""

import logging
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.api_keys import forbid_api_key_auth
from backend.api.auth_mfa import (
    _audit,
    _client_info,
    _get_user_or_404,
    _refuse_if_account_locked,
    _refuse_if_rate_limited,
    _require_password,
)
from backend.auth import session_state
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.persistence import models
from backend.persistence.db import get_db
from backend.security.login_security import login_security
from backend.services import (
    mfa_service,
    passkey_backup_codes,
    passkey_policy,
    passkey_service,
)
from backend.services.passkey_service import PasskeyError

logger = logging.getLogger(__name__)

router = APIRouter()

_GUARDS = [Depends(JWTBearer()), Depends(forbid_api_key_auth)]


class ReauthRequest(BaseModel):
    """The account password, or a code from another factor."""

    password: Optional[str] = Field(None, max_length=1024)
    code: Optional[str] = Field(None, max_length=20)


class RegisterVerifyRequest(BaseModel):
    challenge_id: str = Field(..., max_length=64)
    credential: Dict[str, Any]
    name: str = Field(..., min_length=1, max_length=200)


class RenameRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)


class PreferenceRequest(BaseModel):
    passwordless_enabled: bool


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------


def refusal(status: int, reason: str, detail: str) -> HTTPException:
    """An HTTPException with a stable ``reason`` code beside the text."""
    exc = HTTPException(status_code=status, detail=detail)
    exc.reason = reason
    return exc


def ceremony_refusal(error: PasskeyError) -> HTTPException:
    """The answer for a refused registration or options request."""
    if error.reason == "unavailable":
        return refusal(
            409,
            "passkeys_unavailable",
            _(
                "Passkeys cannot be used with this server's address. Browsers "
                "allow them only over HTTPS with a host name (or on localhost); "
                "ask an administrator to set the console's public address."
            ),
        )
    if error.reason == "busy":
        return refusal(
            429, "busy", _("Too many sign-in attempts are in progress. Try again.")
        )
    if error.reason == "challenge":
        return refusal(
            400,
            "challenge_expired",
            _("The passkey request expired or was already used. Try again."),
        )
    if error.reason == "duplicate":
        return refusal(409, "duplicate", _("This passkey is already registered."))
    if error.reason == "name":
        return refusal(400, "name", _("Give the passkey a name."))
    return refusal(400, "invalid", _("The passkey could not be verified. Try again."))


def _reject_code(db: Session, user: models.User, fastapi_request: Request, action):
    client_ip, user_agent = _client_info(fastapi_request)
    login_security.record_failed_login(user.userid, client_ip, user_agent)
    account_locked = login_security.record_failed_login_for_user(user, db)
    _audit(
        db,
        user,
        f"{action} rejected (bad code)",
        success=False,
        details={"reason": "invalid_code", "account_locked": account_locked},
    )
    db.commit()
    if account_locked:
        raise HTTPException(
            status_code=423,
            detail=_("Account locked due to too many failed login attempts"),
        )
    raise HTTPException(status_code=401, detail=_("Invalid MFA code."))


def require_reauth(
    db: Session,
    user: models.User,
    proof: Optional[ReauthRequest],
    fastapi_request: Request,
    action: str,
) -> None:
    """The password, or a code from the authenticator app or a backup code.

    Wrong answers count toward the account lockout like a wrong password.
    """
    code = (proof.code or "").strip() if proof else ""
    if not code:
        _require_password(
            db, user, proof.password if proof else None, fastapi_request, action
        )
        return
    client_ip, user_agent = _client_info(fastapi_request)
    _refuse_if_rate_limited(user.userid, client_ip, user_agent)
    _refuse_if_account_locked(user, client_ip, user_agent)
    ok, method = mfa_service.verify_user_code(
        db, user.id, code, allowed={"totp", "backup_code"}
    )
    if not ok:
        _reject_code(db, user, fastapi_request, action)
    if method == "backup_code":
        db.commit()
        passkey_backup_codes.note_use(db, user, action)


def _find_own_passkey(db: Session, user, passkey_id: str) -> models.UserPasskey:
    try:
        key = uuid.UUID(str(passkey_id))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=_("Passkey not found.")) from exc
    passkey = (
        db.query(models.UserPasskey)
        .filter(models.UserPasskey.id == key, models.UserPasskey.user_id == user.id)
        .first()
    )
    if passkey is None:
        raise HTTPException(status_code=404, detail=_("Passkey not found."))
    return passkey


def environment() -> Dict[str, Any]:
    party = passkey_service.relying_party()
    return {
        "available": party.problem is None,
        "problem": party.problem,
        "rp_id": party.rp_id,
        "origin": party.origin,
    }


def _summary(db: Session, user: models.User) -> Dict[str, Any]:
    settings = mfa_service.get_settings(db)
    passkeys = passkey_service.list_passkeys(db, user.id)
    due = passkey_policy.user_deadline(db, settings, user)
    active = [p for p in passkeys if p.disabled_at is None]
    return {
        "passkeys": [p.to_dict() for p in passkeys],
        "environment": environment(),
        "passwordless": {
            "policy": passkey_policy.policy_for_user(settings, user.userid),
            "preference": passkey_policy.preference(db, user.id),
            "enabled": passkey_policy.passwordless_enabled(db, settings, user),
        },
        "phishing_resistant": {
            "in_scope": passkey_policy.in_scope(settings, user),
            "deadline": due.isoformat() if due else None,
            "satisfied": bool(active),
        },
        "authenticator_enrolled": mfa_service.is_enrolled(db, user.id),
        "backup_codes_left": passkey_backup_codes.remaining(db, user.id),
        "has_password": bool(user.hashed_password),
    }


def _reissue(fastapi_request: Request, response: Response, userid: str) -> str:
    from backend.api.auth import reissue_session  # noqa: PLC0415

    return reissue_session(fastapi_request, response, userid)


# ---------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------


@router.get("/api/auth/passkeys", dependencies=_GUARDS)
def list_my_passkeys(
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """The signed-in user's passkeys and passkey settings."""
    user = _get_user_or_404(db, current_user)
    return _summary(db, user)


@router.post("/api/auth/passkeys/register/options", dependencies=_GUARDS)
def register_options(
    fastapi_request: Request,
    proof: Optional[ReauthRequest] = Body(None),
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Options for registering a new passkey, after the password (or a code)."""
    user = _get_user_or_404(db, current_user)
    require_reauth(db, user, proof, fastapi_request, "Passkey registration")
    settings = mfa_service.get_settings(db)
    try:
        challenge_id, options = passkey_service.registration_options(
            db, user, settings.issuer_name
        )
    except PasskeyError as exc:
        db.rollback()
        raise ceremony_refusal(exc) from exc
    db.commit()
    return {"challenge_id": challenge_id, "options": options}


@router.post("/api/auth/passkeys/register/verify", dependencies=_GUARDS)
def register_verify(
    request: RegisterVerifyRequest,
    fastapi_request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Store the passkey the browser created."""
    user = _get_user_or_404(db, current_user)
    first_factor = not passkey_policy.has_second_factor(db, user.id)
    first_passkey = not passkey_service.has_any_passkey(db, user.id)
    try:
        passkey = passkey_service.verify_registration(
            db, user, request.challenge_id, request.credential, request.name
        )
    except PasskeyError as exc:
        # The challenge stays spent.
        db.commit()
        _audit(
            db,
            user,
            "Passkey registration failed",
            success=False,
            details={"reason": exc.reason},
        )
        raise ceremony_refusal(exc) from exc
    if first_factor:
        # As with the authenticator app: a session signed in before the
        # account had a second factor must not outlive it.
        session_state.revoke_user_sessions(user)
    # The first passkey comes with backup codes (shown once), unless the
    # user still has some from the authenticator app.
    codes = passkey_backup_codes.issue_if_none(db, user) if first_passkey else None
    db.commit()
    _audit(
        db,
        user,
        "Passkey registered",
        success=True,
        details={
            "passkey_id": str(passkey.id),
            "name": passkey.name,
            "attestation_format": passkey.attestation_format,
            "aaguid": passkey.aaguid,
            "backup_codes_issued": len(codes or []),
        },
    )
    body: Dict[str, Any] = {"passkey": passkey.to_dict()}
    if codes:
        body["backup_codes"] = codes
    if first_factor:
        body["Authorization"] = _reissue(fastapi_request, response, user.userid)
    return body


@router.put("/api/auth/passkeys/{passkey_id}", dependencies=_GUARDS)
def rename_passkey(
    passkey_id: str,
    request: RenameRequest,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Give a passkey a new name."""
    user = _get_user_or_404(db, current_user)
    passkey = _find_own_passkey(db, user, passkey_id)
    try:
        passkey.name = passkey_service.clean_name(request.name)
    except PasskeyError as exc:
        raise ceremony_refusal(exc) from exc
    db.commit()
    _audit(
        db,
        user,
        "Passkey renamed",
        success=True,
        details={"passkey_id": str(passkey.id), "name": passkey.name},
    )
    return {"passkey": passkey.to_dict()}


def _refuse_last_required(db: Session, user, passkey) -> None:
    """Under the phishing-resistant requirement the last usable passkey
    cannot be removed: the next sign-in would be refused."""
    settings = mfa_service.get_settings(db)
    if passkey.disabled_at is not None or not passkey_policy.in_scope(settings, user):
        return
    if len(passkey_service.active_passkeys(db, user.id)) > 1:
        return
    raise refusal(
        409,
        "last_passkey_required",
        _(
            "Your account must sign in with a passkey. Register another "
            "passkey before removing this one."
        ),
    )


@router.post("/api/auth/passkeys/{passkey_id}/remove", dependencies=_GUARDS)
def remove_passkey(
    passkey_id: str,
    fastapi_request: Request,
    response: Response,
    proof: Optional[ReauthRequest] = Body(None),
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Remove a passkey; needs the password or another factor."""
    user = _get_user_or_404(db, current_user)
    passkey = _find_own_passkey(db, user, passkey_id)
    require_reauth(db, user, proof, fastapi_request, "Passkey removal")
    _refuse_last_required(db, user, passkey)
    details = {"passkey_id": str(passkey.id), "name": passkey.name}
    db.delete(passkey)
    # Whoever used the passkey must not stay signed in elsewhere.
    session_state.revoke_user_sessions(user)
    db.commit()
    _audit(db, user, "Passkey removed", success=True, details=details)
    return {
        "removed": True,
        "Authorization": _reissue(fastapi_request, response, user.userid),
    }


@router.put("/api/auth/passkey-preferences", dependencies=_GUARDS)
def set_passwordless(
    request: PreferenceRequest,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Turn passwordless sign-in on or off for the signed-in user."""
    user = _get_user_or_404(db, current_user)
    settings = mfa_service.get_settings(db)
    policy = passkey_policy.policy_for_user(settings, user.userid)
    if request.passwordless_enabled and policy == passkey_policy.POLICY_FORBIDDEN:
        raise refusal(
            409,
            "passwordless_forbidden",
            _("Your administrator does not allow passwordless sign-in."),
        )
    if not request.passwordless_enabled and policy == passkey_policy.POLICY_REQUIRED:
        raise refusal(
            409,
            "passwordless_required",
            _("Your administrator requires passwordless sign-in to stay on."),
        )
    if request.passwordless_enabled and not passkey_service.has_passkey(db, user.id):
        raise refusal(
            409,
            "no_passkey",
            _("Register a passkey before turning on passwordless sign-in."),
        )
    passkey_policy.set_preference(db, user.id, request.passwordless_enabled)
    db.commit()
    _audit(
        db,
        user,
        "Passwordless sign-in "
        + ("enabled" if request.passwordless_enabled else "disabled"),
        success=True,
    )
    return _summary(db, user)


@router.post("/api/auth/passkeys/backup-codes/regenerate", dependencies=_GUARDS)
def regenerate_passkey_backup_codes(
    fastapi_request: Request,
    proof: Optional[ReauthRequest] = Body(None),
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """A new set of backup codes for a passkey user (the old set stops
    working); needs the password or a backup code."""
    user = _get_user_or_404(db, current_user)
    if mfa_service.is_enrolled(db, user.id):
        raise refusal(
            409,
            "use_authenticator",
            _(
                "Your backup codes come with your authenticator app. Get new "
                "ones from its card."
            ),
        )
    if not passkey_service.has_any_passkey(db, user.id):
        raise refusal(409, "no_passkey", _("Register a passkey first."))
    require_reauth(db, user, proof, fastapi_request, "Backup code regeneration")
    codes = passkey_backup_codes.regenerate(db, user)
    db.commit()
    _audit(
        db,
        user,
        "Passkey backup codes regenerated",
        success=True,
        details={"backup_code_count": len(codes)},
    )
    return {"backup_codes": codes}
