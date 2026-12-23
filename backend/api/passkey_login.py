# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Signing in with a passkey.

Two ways, both ending in the same session the password sign-in mints:

* **Second factor.**  After the password, ``/api/login`` answers
  ``{mfa_required, pending_token, methods}``; with a passkey registered,
  ``methods`` starts with "passkey".  The page asks
  ``/api/auth/mfa/passkey/options`` (with the pending token) and sends the
  browser's answer to ``/api/auth/mfa/passkey/verify``.  The same limits as
  a typed code apply: the pending token's attempt budget, the per-IP block
  and the account lockout; a refused answer counts like a wrong code.
* **Passwordless.**  The email field offers the passkeys the browser holds
  for this site (conditional mediation); ``/api/auth/passkey/login/options``
  hands out a challenge with no user attached, and
  ``/api/auth/passkey/login/verify`` finds the account from the credential.
  It works only for accounts whose passwordless sign-in is on (the user's
  choice, or the policy) and never for accounts that sign in through a
  directory (their password is checked there).  User verification is
  required, so the passkey stands for both factors.

A passkey whose signature counter went backwards is refused, disabled,
audited and reported (``passkey_alerts.notify_clone``).
"""

import logging
from typing import Any, Dict, NoReturn, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.api.auth_mfa import (
    _audit,
    _challenge_expired,
    _client_info,
    _record_successful_login,
    _refuse_if_account_locked,
    _refuse_if_rate_limited,
)
from backend.api.passkeys import ceremony_refusal, environment, refusal
from backend.auth.auth_handler import decode_mfa_pending_token, sign_session
from backend.config import config
from backend.i18n import _
from backend.persistence import models
from backend.persistence.db import get_db
from backend.persistence.models import PURPOSE_PASSWORDLESS, PURPOSE_SECOND_FACTOR
from backend.security.login_security import login_security
from backend.security.mfa_pending_guard import mfa_pending_guard
from backend.services import mfa_service, passkey_alerts, passkey_policy
from backend.services import passkey_service
from backend.services.passkey_service import PasskeyCloned, PasskeyError

logger = logging.getLogger(__name__)

router = APIRouter()

# The name failures of anonymous passwordless attempts are recorded under
# when no account could be found (the per-IP counters are what matter).
_UNKNOWN = "passkey-sign-in"
# The audit-log description of a refused passwordless sign-in.
_PASSWORDLESS_FAILED = "Passkey sign-in failed"


class PendingRequest(BaseModel):
    pending_token: str = Field(..., max_length=4096)


class PendingVerifyRequest(BaseModel):
    pending_token: str = Field(..., max_length=4096)
    challenge_id: str = Field(..., max_length=64)
    credential: Dict[str, Any]


class PasswordlessVerifyRequest(BaseModel):
    challenge_id: str = Field(..., max_length=64)
    credential: Dict[str, Any]


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------


def _issue_session(response: Response, user: models.User) -> str:
    """The access token and refresh cookie, as every other sign-in sets them."""
    from backend.api.auth import (  # noqa: PLC0415  pylint: disable=import-outside-toplevel
        _default_tenant_id_for_user,
        _is_secure_cookie_enabled,
        _set_refresh_cookie,
    )

    tenant_id = _default_tenant_id_for_user(user.userid)
    access_token, refresh_token = sign_session(user.userid, tenant_id=tenant_id)
    _set_refresh_cookie(
        response,
        refresh_token,
        config.get_jwt_refresh_timeout(),
        _is_secure_cookie_enabled(config.get_config()),
    )
    return access_token


def _cloned(
    db: Session, user: models.User, exc: PasskeyCloned, client_ip, user_agent
) -> NoReturn:
    """Disable, audit, alert, count the failure and refuse.

    The challenge stays spent (the claim is committed with the rest)."""
    passkey = exc.passkey
    passkey_service.disable_cloned(db, passkey)
    login_security.record_failed_login(user.userid, client_ip, user_agent)
    login_security.record_failed_login_for_user(user, db)
    db.commit()
    _audit(
        db,
        user,
        "Passkey refused: signature counter went backwards (cloned key); "
        "passkey disabled",
        success=False,
        details={
            "reason": "passkey_cloned",
            "passkey_id": str(passkey.id),
            "stored_sign_count": exc.stored,
            "received_sign_count": exc.received,
        },
    )
    passkey_alerts.notify_clone(db, user, passkey)
    raise refusal(
        401,
        "passkey_cloned",
        _(
            "This passkey was refused because a copy of it appears to exist, "
            "and it has been disabled. Sign in another way and tell your "
            "administrator."
        ),
    )


def _reject(
    db: Session,
    user: Optional[models.User],
    client_ip: str,
    user_agent: str,
    reason: str,
    description: str,
) -> NoReturn:
    """A refused passkey answer counts like a wrong code."""
    login_security.record_failed_login(
        user.userid if user else _UNKNOWN, client_ip, user_agent
    )
    account_locked = (
        login_security.record_failed_login_for_user(user, db) if user else False
    )
    db.commit()
    _audit(
        db,
        user,
        description,
        success=False,
        details={"reason": reason, "account_locked": account_locked},
    )
    if account_locked:
        raise HTTPException(
            status_code=423,
            detail=_("Account locked due to too many failed login attempts"),
        )
    raise refusal(
        401, "passkey_invalid", _("The passkey could not be verified. Try again.")
    )


def _pending_user(db: Session, pending_token: str, client_ip, user_agent):
    """The account and ``jti`` of a live MFA-pending token, or 401."""
    pending = decode_mfa_pending_token(pending_token)
    jti = pending.get("jti") if pending else None
    if not jti:
        raise _challenge_expired()
    userid = str(pending.get("user_id"))
    _refuse_if_rate_limited(userid, client_ip, user_agent)
    user = db.query(models.User).filter(models.User.userid == userid).first()
    if not user or not user.active:
        raise HTTPException(status_code=401, detail=_("Invalid MFA challenge."))
    _refuse_if_account_locked(user, client_ip, user_agent)
    return user, jti, float(pending.get("expires", 0))


def _refuse_if_ip_limited(client_ip: str) -> None:
    if login_security.is_ip_blocked(client_ip) or login_security.is_rate_limited(
        client_ip
    ):
        raise HTTPException(
            status_code=429,
            detail=_("Too many login attempts, please try again later"),
        )


# ---------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------


# nosemgrep: sysmanage-route-without-auth -- read before sign-in: says whether passkeys can work here
@router.get("/api/auth/passkeys/environment")
def passkey_environment():
    """Whether this server's address allows passkeys, before anyone signs in."""
    return environment()


# nosemgrep: sysmanage-route-without-auth -- MFA step: needs the MFA-pending token
@router.post("/api/auth/mfa/passkey/options")
def second_factor_options(
    request: PendingRequest,
    fastapi_request: Request,
    db: Session = Depends(get_db),
):
    """Options for ``navigator.credentials.get`` naming the user's passkeys."""
    client_ip, user_agent = _client_info(fastapi_request)
    user, jti, _expires = _pending_user(
        db, request.pending_token, client_ip, user_agent
    )
    if not passkey_service.has_passkey(db, user.id):
        raise refusal(
            400, "no_passkey", _("No passkey is registered for this account.")
        )
    try:
        challenge_id, options = passkey_service.authentication_options(
            db, PURPOSE_SECOND_FACTOR, user=user, pending_jti=jti
        )
    except PasskeyError as exc:
        db.rollback()
        raise ceremony_refusal(exc) from exc
    db.commit()
    return {"challenge_id": challenge_id, "options": options}


def _check_second_factor(db: Session, user, jti: str, request) -> None:
    expected = passkey_service.claim_challenge(
        db,
        request.challenge_id,
        PURPOSE_SECOND_FACTOR,
        user_id=user.id,
        pending_jti=jti,
    )
    parsed, passkey = passkey_service.find_credential(db, request.credential)
    if passkey.user_id != user.id:
        raise PasskeyError("unknown")
    passkey_service.verify_assertion(parsed, passkey, expected)


# nosemgrep: sysmanage-route-without-auth -- MFA step: needs the MFA-pending token
@router.post("/api/auth/mfa/passkey/verify")
def second_factor_verify(
    request: PendingVerifyRequest,
    response: Response,
    fastapi_request: Request,
    db: Session = Depends(get_db),
):
    """Finish the sign-in with the passkey as the second factor."""
    client_ip, user_agent = _client_info(fastapi_request)
    user, jti, expires = _pending_user(db, request.pending_token, client_ip, user_agent)
    if not mfa_pending_guard.begin_attempt(jti, expires):
        raise _challenge_expired()
    try:
        _check_second_factor(db, user, jti, request)
    except PasskeyCloned as exc:
        _cloned(db, user, exc, client_ip, user_agent)
    except PasskeyError as exc:
        _reject(
            db, user, client_ip, user_agent, exc.reason, "MFA verify failed (passkey)"
        )
    if not mfa_pending_guard.mark_used(jti):
        db.rollback()
        raise _challenge_expired()
    _record_successful_login(db, user, client_ip, user_agent)
    db.commit()
    _audit(
        db,
        user,
        "MFA verify success (passkey)",
        success=True,
        details={"method": "passkey"},
    )
    return {"Authorization": _issue_session(response, user), "method": "passkey"}


# nosemgrep: sysmanage-route-without-auth -- passwordless sign-in: anonymous by design, per-IP limited
@router.post("/api/auth/passkey/login/options")
def passwordless_options(fastapi_request: Request, db: Session = Depends(get_db)):
    """A challenge for a passwordless sign-in (no user attached yet)."""
    client_ip = _client_info(fastapi_request)[0]
    _refuse_if_ip_limited(client_ip)
    try:
        challenge_id, options = passkey_service.authentication_options(
            db, PURPOSE_PASSWORDLESS
        )
    except PasskeyError as exc:
        db.rollback()
        raise ceremony_refusal(exc) from exc
    db.commit()
    return {"challenge_id": challenge_id, "options": options}


def _passwordless_user(db: Session, request, client_ip, user_agent):
    """Spend the challenge, find and check the account and the passkey."""
    try:
        expected = passkey_service.claim_challenge(
            db, request.challenge_id, PURPOSE_PASSWORDLESS
        )
        parsed, passkey = passkey_service.find_credential(db, request.credential)
    except PasskeyError as exc:
        _reject(db, None, client_ip, user_agent, exc.reason, _PASSWORDLESS_FAILED)
    user = db.query(models.User).filter(models.User.id == passkey.user_id).first()
    if user is None or not user.active:
        _reject(db, None, client_ip, user_agent, "inactive", _PASSWORDLESS_FAILED)
    _refuse_if_account_locked(user, client_ip, user_agent)
    if not passkey_service.user_handle_matches(parsed, user):
        _reject(db, user, client_ip, user_agent, "user_handle", _PASSWORDLESS_FAILED)
    try:
        passkey_service.verify_assertion(parsed, passkey, expected)
    except PasskeyCloned as exc:
        _cloned(db, user, exc, client_ip, user_agent)
    except PasskeyError as exc:
        _reject(db, user, client_ip, user_agent, exc.reason, _PASSWORDLESS_FAILED)
    return user


def _refuse_if_not_passwordless(db: Session, user: models.User) -> None:
    """Passwordless must be on for the account, and the account must not
    sign in through a directory."""
    settings = mfa_service.get_settings(db)
    if not getattr(
        user, "external_idp_provider_id", None
    ) and passkey_policy.passwordless_enabled(db, settings, user):
        return
    db.commit()
    _audit(
        db,
        user,
        "Passkey sign-in refused (passwordless not enabled)",
        success=False,
        details={"reason": "passwordless_not_enabled"},
    )
    raise refusal(
        403,
        "passwordless_not_enabled",
        _(
            "Passwordless sign-in is not turned on for this account. Sign in "
            "with your email address and password, then use your passkey."
        ),
    )


# nosemgrep: sysmanage-route-without-auth -- passwordless sign-in: the passkey assertion is the credential
@router.post("/api/auth/passkey/login/verify")
def passwordless_verify(
    request: PasswordlessVerifyRequest,
    response: Response,
    fastapi_request: Request,
    db: Session = Depends(get_db),
):
    """Sign in with a passkey alone (it verified the user: both factors)."""
    client_ip, user_agent = _client_info(fastapi_request)
    _refuse_if_ip_limited(client_ip)
    user = _passwordless_user(db, request, client_ip, user_agent)
    _refuse_if_not_passwordless(db, user)
    _record_successful_login(db, user, client_ip, user_agent)
    db.commit()
    _audit(
        db,
        user,
        "Passkey sign-in (passwordless)",
        success=True,
        details={"method": "passkey_passwordless"},
    )
    return {
        "Authorization": _issue_session(response, user),
        "userid": user.userid,
        "method": "passkey_passwordless",
    }
