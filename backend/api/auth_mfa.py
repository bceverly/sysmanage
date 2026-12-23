# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Multi-Factor Authentication endpoints (Phase 10.3).

Routes:

  POST /api/auth/mfa/enroll/start
      Authenticated.  Generate a fresh TOTP secret for the current
      user and return the provisioning URI + base32 secret + QR-friendly
      otpauth URL.  The secret is stored encrypted; final enrollment
      isn't recorded until ``enroll/complete`` succeeds.  Replacing a
      confirmed enrollment requires the user's current password, and the
      new secret waits beside the old one, which keeps working until the
      new one is confirmed.

  POST /api/auth/mfa/enroll/complete
      Authenticated.  Verify the user's first TOTP code, then issue
      backup codes.  Returns the plaintext backup codes exactly once --
      they are never retrievable again.  Confirming a replacement
      requires the current password again.

  POST /api/auth/mfa/verify
      Anonymous (uses an MFA-pending token from the login response).
      Exchanges the pending token + a TOTP / backup / emailed code for a
      real session JWT.

  POST /api/auth/mfa/email/request
      Anonymous (same MFA-pending token).  Emails a one-time code to the
      account's address; rate limited per token and per account.

  POST /api/auth/mfa/disable
      Authenticated.  Requires the user's current password to remove
      the enrollment row.

  GET /api/auth/mfa/status
      Authenticated.  Returns the current user's enrollment shape
      (enrolled_at / last_used_at / remaining backup codes / whether
      admin-required-policy applies to them).

  POST /api/auth/mfa/backup-codes/regenerate
      Authenticated.  Requires a fresh TOTP code to invalidate the
      old backup codes and return a new set.

  GET /api/settings/mfa
      Authenticated (admin).  Return the singleton MfaSettings row.

  PUT /api/settings/mfa
      Authenticated (admin).  Update issuer / digits / period /
      backup-code-count / admin_required / grace_period_days.
"""

import logging
from datetime import datetime, timezone
from typing import List, NoReturn, Optional

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.auth import session_state
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.auth.auth_handler import (
    decode_mfa_pending_token,
    sign_session,
)
from backend.config import config
from backend.i18n import _, request_language
from backend.persistence import models
from backend.persistence.db import get_db
from backend.security.login_security import login_security
from backend.security.mfa_pending_guard import (
    EMAIL_OK,
    EMAIL_SPENT,
    EMAIL_TOO_MANY,
    mfa_pending_guard,
)
from backend.security.roles import load_user_roles, SecurityRoles
from backend.services import mfa_service, passkey_backup_codes, passkey_policy
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.services.user_language import first_language

logger = logging.getLogger(__name__)
argon2_hasher = PasswordHasher()

router = APIRouter()


# ---------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------


class EnrollStartResponse(BaseModel):
    """Response from ``enroll/start`` -- URI for the authenticator app +
    the raw secret for users who can't scan the QR."""

    secret: str
    provisioning_uri: str
    issuer: str
    account_name: str


class EnrollStartRequest(BaseModel):
    """Body of ``enroll/start``.  ``password`` is needed only when it
    would replace an enrollment that is already confirmed."""

    password: Optional[str] = None


class EnrollCompleteRequest(BaseModel):
    code: str = Field(..., min_length=4, max_length=10)
    # Needed only when confirming the replacement of a confirmed enrollment.
    password: Optional[str] = None


class EnrollCompleteResponse(BaseModel):
    backup_codes: List[str]
    enrolled_at: str
    # Enrolling or replacing the second factor ends every other session of
    # the account; this one continues on this token (and the new refresh
    # cookie set with it).
    Authorization: Optional[str] = None


class VerifyRequest(BaseModel):
    pending_token: str
    code: str = Field(..., min_length=4, max_length=20)


class EmailRequestRequest(BaseModel):
    """Request body for /api/auth/mfa/email/request.

    Re-uses the same MFA-pending token the verify endpoint accepts --
    the user has already passed the password step but not yet the
    second factor.  No other fields: ``user_id`` and ``email`` are
    decoded from the token + looked up in the DB to avoid an open
    "send me a code to <arbitrary email>" vector.  ``language`` is the
    login page's language, so the email reads like the page did; an
    unknown value falls back to the server's language.
    """

    pending_token: str
    language: Optional[str] = Field(None, max_length=16)


class DisableRequest(BaseModel):
    password: str


class RegenerateRequest(BaseModel):
    code: str = Field(..., min_length=4, max_length=10)


class StatusResponse(BaseModel):
    enrolled: bool
    enrolled_at: Optional[str] = None
    last_used_at: Optional[str] = None
    last_used_method: Optional[str] = None
    remaining_backup_codes: int = 0
    admin_required: bool = False
    grace_period_days: int = 14


class MfaSettingsRequest(BaseModel):
    issuer_name: Optional[str] = Field(None, min_length=1, max_length=120)
    totp_digits: Optional[int] = Field(None, ge=6, le=8)
    totp_period_seconds: Optional[int] = Field(None, ge=15, le=120)
    backup_code_count: Optional[int] = Field(None, ge=0, le=20)
    admin_required: Optional[bool] = None
    grace_period_days: Optional[int] = Field(None, ge=0, le=365)


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------


def _get_user_or_404(db: Session, userid: str) -> models.User:
    user = db.query(models.User).filter(models.User.userid == userid).first()
    if not user:
        raise HTTPException(status_code=404, detail=_("User not found"))
    return user


def _audit(
    db: Session,
    user: Optional[models.User],
    description: str,
    success: bool,
    details: Optional[dict] = None,
) -> None:
    AuditService.log(
        db=db,
        user_id=user.id if user else None,
        username=user.userid if user else None,
        action_type=ActionType.LOGIN,
        entity_type=EntityType.USER,
        entity_id=str(user.id) if user else None,
        entity_name=user.userid if user else None,
        description=description,
        result=Result.SUCCESS if success else Result.FAILURE,
        details=details or {},
    )


def _challenge_expired() -> HTTPException:
    """The 401 for a pending token that is expired, spent, or out of
    guesses: in every case the user has to log in again.  ``reason`` is
    the stable code the login page keys on: ``detail`` is translated."""
    refusal = HTTPException(
        status_code=401,
        detail=_("MFA challenge expired -- please log in again."),
    )
    refusal.reason = MFA_CHALLENGE_EXPIRED
    return refusal


# Machine-readable, never translated (see the exception handler's envelope).
MFA_CHALLENGE_EXPIRED = "mfa_challenge_expired"


def _client_info(fastapi_request: Request):
    """Client address + user agent, taken the way the password login
    takes them so both steps count against the same per-IP limits."""
    client = getattr(fastapi_request, "client", None)
    client_ip = client.host if client is not None else "unknown"
    user_agent = fastapi_request.headers.get("user-agent", "unknown")
    return client_ip, user_agent


def _refuse_if_rate_limited(userid: str, client_ip: str, user_agent: str) -> None:
    """Apply the password login's per-IP block + rate limit to the
    second factor, with the same 429 and messages."""
    is_allowed, reason = login_security.validate_login_attempt(userid, client_ip)
    if is_allowed:
        return
    login_security.record_failed_login(userid, client_ip, user_agent)
    # `reason` is one of the N_()-marked rate-limit messages returned by
    # LoginSecurityValidator.validate_login_attempt(), as in api/auth.py.
    # i18n: dynamic -- resolved from N_()-marked constants in login_security
    raise HTTPException(status_code=429, detail=_(reason))


def _refuse_if_account_locked(
    user: models.User, client_ip: str, user_agent: str
) -> None:
    """Same 423 the password login returns for a locked account."""
    if not login_security.is_user_account_locked(user):
        return
    login_security.record_failed_login(user.userid, client_ip, user_agent)
    raise HTTPException(
        status_code=423,
        detail=_("Account is locked due to too many failed login attempts"),
    )


def _reject_wrong_code(
    db: Session, user: models.User, client_ip: str, user_agent: str
) -> None:
    """A wrong second-factor code counts exactly like a wrong password:
    per IP (blocks the address after repeated failures) and per account
    (locks it after the configured number of failed logins)."""
    login_security.record_failed_login(user.userid, client_ip, user_agent)
    account_locked = login_security.record_failed_login_for_user(user, db)
    _audit(
        db,
        user,
        "MFA verify failed",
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


def _password_matches(user: models.User, password: Optional[str]) -> bool:
    """True when ``password`` is the user's current account password.
    An account with no usable hash (single sign-on only) never matches."""
    if not password or not user.hashed_password:
        return False
    try:
        return bool(argon2_hasher.verify(user.hashed_password, password))
    except (VerificationError, InvalidHashError):
        return False


def _require_password(
    db: Session,
    user: models.User,
    password: Optional[str],
    fastapi_request: Request,
    action: str,
) -> None:
    """Refuse unless ``password`` is the user's current password.

    Guards the operations that would let a stolen session remove or
    replace the second factor.  A wrong password counts exactly like a
    wrong password at login: per IP and toward the account lockout, and
    a locked account or blocked address is refused before the check so
    the lock cannot be used to keep guessing.  ``action`` names the
    operation in the audit log ("MFA disable", "MFA re-enrollment").
    """
    client_ip, user_agent = _client_info(fastapi_request)
    _refuse_if_rate_limited(user.userid, client_ip, user_agent)
    _refuse_if_account_locked(user, client_ip, user_agent)
    if _password_matches(user, password):
        return
    if not password:
        # Nothing was guessed, so nothing is counted.
        _audit(
            db,
            user,
            f"{action} rejected (no password)",
            success=False,
            details={"reason": "missing_password"},
        )
        raise HTTPException(status_code=401, detail=_("Invalid password."))
    login_security.record_failed_login(user.userid, client_ip, user_agent)
    account_locked = login_security.record_failed_login_for_user(user, db)
    _audit(
        db,
        user,
        f"{action} rejected (bad password)",
        success=False,
        details={"reason": "invalid_password", "account_locked": account_locked},
    )
    db.commit()
    if account_locked:
        raise HTTPException(
            status_code=423,
            detail=_("Account locked due to too many failed login attempts"),
        )
    raise HTTPException(status_code=401, detail=_("Invalid password."))


def _record_successful_login(
    db: Session, user: models.User, client_ip: str, user_agent: str
) -> None:
    """The login is complete: reset the counters the password login
    left running (see api/auth.py) and stamp the last access."""
    login_security.record_successful_login(user.userid, client_ip, user_agent)
    login_security.reset_failed_login_attempts(user, db)
    user.last_access = datetime.now(timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------------
# Enrollment
# ---------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@router.post(
    "/api/auth/mfa/enroll/start",
    response_model=EnrollStartResponse,
    dependencies=[Depends(JWTBearer())],
)
def enroll_start(
    fastapi_request: Request,
    request: Optional[EnrollStartRequest] = Body(None),
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Generate a fresh TOTP secret and return its provisioning URI.

    First enrollment (no row, or a row never confirmed with a code):
    the secret goes straight into the row, no password needed.

    Replacing a confirmed enrollment needs the current password, so a
    stolen session cannot swap the second factor for its own.  The new
    secret is kept as pending: the old secret and backup codes keep
    working until ``enroll/complete`` confirms the new one.
    """
    user = _get_user_or_404(db, current_user)
    settings = mfa_service.get_settings(db)
    secret = mfa_service.generate_totp_secret()
    encrypted = mfa_service.encrypt_secret(secret)

    enrollment = mfa_service.get_enrollment(db, user.id)
    if enrollment is None:
        enrollment = models.UserMfaEnrollment(
            user_id=user.id,
            totp_secret_encrypted=encrypted,
            backup_codes_hashed=[],
            enrolled_at=_now(),
        )
        db.add(enrollment)
        description = "MFA enrollment started"
    elif enrollment.confirmed_at is None:
        # Never confirmed: nothing to protect yet, start over.
        enrollment.totp_secret_encrypted = encrypted
        enrollment.pending_totp_secret_encrypted = None
        enrollment.backup_codes_hashed = []
        enrollment.last_used_at = None
        enrollment.last_used_method = None
        enrollment.last_totp_step = None
        description = "MFA enrollment started"
    else:
        _require_password(
            db,
            user,
            request.password if request else None,
            fastapi_request,
            "MFA re-enrollment",
        )
        enrollment.pending_totp_secret_encrypted = encrypted
        description = "MFA re-enrollment started"
    db.commit()

    uri = mfa_service.provisioning_uri(secret, user.userid, settings)
    _audit(db, user, description, success=True)
    return EnrollStartResponse(
        secret=secret,
        provisioning_uri=uri,
        issuer=settings.issuer_name,
        account_name=user.userid,
    )


def _not_started() -> HTTPException:
    return HTTPException(
        status_code=400,
        detail=_("Call enroll/start before enroll/complete."),
    )


def _reject_enroll_code(db: Session, user: models.User) -> NoReturn:
    _audit(
        db,
        user,
        "MFA enrollment verify failed",
        success=False,
        details={"reason": "invalid_totp_code"},
    )
    raise HTTPException(status_code=400, detail=_("Invalid TOTP code."))


def _confirm_replacement(
    db: Session,
    user: models.User,
    enrollment: models.UserMfaEnrollment,
    request: EnrollCompleteRequest,
    fastapi_request: Request,
    settings,
) -> None:
    """Swap a confirmed enrollment for its pending secret, once the
    password and a code from the new secret check out."""
    _require_password(db, user, request.password, fastapi_request, "MFA re-enrollment")
    secret = mfa_service.decrypt_secret(enrollment.pending_totp_secret_encrypted)
    step = mfa_service.match_totp_step(secret, request.code, settings)
    if step is None:
        _reject_enroll_code(db, user)
    enrollment.totp_secret_encrypted = enrollment.pending_totp_secret_encrypted
    enrollment.pending_totp_secret_encrypted = None
    # The confirming code is spent: it cannot be replayed at login.
    enrollment.last_totp_step = step
    enrollment.last_used_at = None
    enrollment.last_used_method = None


@router.post(
    "/api/auth/mfa/enroll/complete",
    response_model=EnrollCompleteResponse,
    dependencies=[Depends(JWTBearer())],
)
def enroll_complete(
    request: EnrollCompleteRequest,
    fastapi_request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Verify the first TOTP code, then issue backup codes.

    Returns the plaintext backup codes ONCE -- store-and-forget design.
    For a re-enrollment the code must come from the pending secret and
    the password is checked again; only then does the new secret (and a
    new set of backup codes) replace the old ones.
    """
    user = _get_user_or_404(db, current_user)
    enrollment = mfa_service.get_enrollment(db, user.id)
    if enrollment is None or not enrollment.totp_secret_encrypted:
        raise _not_started()
    settings = mfa_service.get_settings(db)
    if enrollment.confirmed_at is not None:
        if not enrollment.pending_totp_secret_encrypted:
            # Nothing pending: there is nothing to confirm, and this must
            # not become a way to swap the backup codes with a live code.
            raise _not_started()
        _confirm_replacement(db, user, enrollment, request, fastapi_request, settings)
        description = "MFA re-enrollment completed"
    else:
        if not mfa_service.verify_and_claim_totp(
            db, enrollment, request.code, settings
        ):
            _reject_enroll_code(db, user)
        description = "MFA enrollment completed"

    plaintext_backup = mfa_service.generate_backup_codes(settings.backup_code_count)
    enrollment.backup_codes_hashed = mfa_service.hash_backup_codes(plaintext_backup)
    # One set per user: this one replaces any set issued with a passkey.
    passkey_backup_codes.clear(db, user.id)
    enrollment.enrolled_at = _now()
    enrollment.confirmed_at = enrollment.enrolled_at
    # A session signed in before the second factor existed (or with the
    # authenticator being replaced, perhaps a lost phone) must not outlive
    # it: every other session ends (ROADMAP 28.5).
    session_state.revoke_user_sessions(user)
    db.commit()

    _audit(
        db,
        user,
        description,
        success=True,
        details={"backup_code_count": len(plaintext_backup)},
    )
    from backend.api.auth import reissue_session  # noqa: PLC0415

    return EnrollCompleteResponse(
        backup_codes=plaintext_backup,
        enrolled_at=enrollment.enrolled_at.isoformat(),
        Authorization=reissue_session(fastapi_request, response, user.userid),
    )


# ---------------------------------------------------------------------
# Login challenge -- anonymous endpoint, validates MFA-pending token
# ---------------------------------------------------------------------


# nosemgrep: sysmanage-route-without-auth -- MFA step: needs the MFA-pending token
@router.post("/api/auth/mfa/verify")
def mfa_verify(
    request: VerifyRequest,
    response: Response,
    fastapi_request: Request,
    db: Session = Depends(get_db),
):
    """Exchange an MFA-pending token + TOTP / backup code for a real
    session JWT.  Called by the login UI after ``/api/login`` returned
    ``{mfa_required: true, pending_token: "..."}`` instead of a session.

    Guessing is limited three ways: a wrong code counts like a wrong
    password (per-IP block and per-account lockout, the hard limit since
    it is kept in the database), and each pending token allows only
    ``mfa_pending_guard.MAX_ATTEMPTS`` checks and mints one session.
    """
    client_ip, user_agent = _client_info(fastapi_request)
    pending = decode_mfa_pending_token(request.pending_token)
    jti = pending.get("jti") if pending else None
    if not jti:
        raise _challenge_expired()
    userid = str(pending.get("user_id"))
    _refuse_if_rate_limited(userid, client_ip, user_agent)
    if not mfa_pending_guard.begin_attempt(jti, float(pending.get("expires", 0))):
        raise _challenge_expired()
    user = db.query(models.User).filter(models.User.userid == userid).first()
    if not user or not user.active:
        raise HTTPException(status_code=401, detail=_("Invalid MFA challenge."))
    _refuse_if_account_locked(user, client_ip, user_agent)

    # A user the phishing-resistant requirement covers, who has a passkey,
    # may type a backup code only (passkey_policy.code_methods_allowed).
    allowed = passkey_policy.code_methods_allowed(
        db, mfa_service.get_settings(db), user
    )
    ok, method = mfa_service.verify_user_code(
        db, user.id, request.code, allowed=allowed
    )
    if not ok:
        _reject_wrong_code(db, user, client_ip, user_agent)
    if not mfa_pending_guard.mark_used(jti):
        # Another request already logged in with this token.
        db.rollback()
        raise _challenge_expired()
    _record_successful_login(db, user, client_ip, user_agent)

    db.commit()
    _audit(
        db,
        user,
        f"MFA verify success ({method})",
        success=True,
        details={"method": method},
    )
    if method == "backup_code":
        passkey_backup_codes.note_use(db, user, "sign-in")
    # Land the user in their sticky/default tenant, same as the password path
    # (MFA completion is where the final token is minted for MFA users).
    from backend.api.auth import _default_tenant_id_for_user  # noqa: PLC0415

    tenant_id = _default_tenant_id_for_user(user.userid)
    # The refresh cookie, as the password and single sign-on paths set it.
    # Without it every MFA user was signed out when the first access token
    # expired -- an hour after login, however busy (production, 2026-12-01:
    # MFA login 13:30:11, three refreshes refused 403 at 14:30:15).
    from backend.api.auth import (  # noqa: PLC0415  pylint: disable=import-outside-toplevel
        _is_secure_cookie_enabled,
        _set_refresh_cookie,
    )

    access_token, refresh_token = sign_session(user.userid, tenant_id=tenant_id)
    _set_refresh_cookie(
        response,
        refresh_token,
        config.get_jwt_refresh_timeout(),
        _is_secure_cookie_enabled(config.get_config()),
    )
    return {
        "Authorization": access_token,
        "method": method,
    }


def _reserve_email_code(jti: str, userid: str, expires_at: float) -> None:
    """Count one emailed code against the pending token, or refuse.

    At most ``MAX_EMAIL_REQUESTS`` codes per pending token and one per
    ``EMAIL_COOLDOWN_SECONDS`` per token and per account (see
    ``mfa_pending_guard``), so someone who has the password cannot flood
    the user's inbox.
    """
    verdict = mfa_pending_guard.begin_email_request(jti, userid, expires_at)
    if verdict == EMAIL_OK:
        return
    if verdict == EMAIL_SPENT:
        raise _challenge_expired()
    if verdict == EMAIL_TOO_MANY:
        raise HTTPException(
            status_code=429,
            detail=_(
                "No more codes can be sent for this sign-in. Use the last "
                "code you received, or sign in again."
            ),
        )
    raise HTTPException(
        status_code=429,
        detail=_(
            "A code was sent less than a minute ago. Wait a minute before "
            "asking for another."
        ),
    )


def _send_email_code(
    db: Session,
    user: models.User,
    fastapi_request: Request,
    language: Optional[str] = None,
) -> None:
    """Email a fresh code to an enrolled user; 503 when it cannot be sent."""
    # Source IP is best-effort and only recorded on the challenge row.
    client = getattr(fastapi_request, "client", None)
    source_ip = client.host if client is not None else None
    # The login page's language, else the request's, else the language the
    # user last used the UI in, else the server's.
    sent = mfa_service.request_email_otp(
        db,
        user_id=user.id,
        user_email=user.userid,
        ip_address=source_ip,
        language=first_language(
            language, request_language(), getattr(user, "preferred_language", None)
        ),
    )
    _audit(
        db,
        user,
        "MFA email-OTP requested",
        success=sent,
        details={"sent": sent},
    )
    db.commit()
    if not sent:
        raise HTTPException(
            status_code=503,
            detail=_(
                "The code could not be sent by email. Use your authenticator "
                "app or a backup code, or ask an administrator to check the "
                "email settings."
            ),
        )


def _email_code_allowed(db: Session, user: models.User) -> bool:
    """A second factor exists (authenticator app or passkey) and the
    phishing-resistant requirement does not rule emailed codes out."""
    if not passkey_policy.has_second_factor(db, user.id):
        return False
    allowed = passkey_policy.code_methods_allowed(
        db, mfa_service.get_settings(db), user
    )
    return "email_otp" in allowed


# nosemgrep: sysmanage-route-without-auth -- MFA step: needs the MFA-pending token
@router.post("/api/auth/mfa/email/request")
def mfa_email_request(
    request: EmailRequestRequest,
    fastapi_request: Request,
    db: Session = Depends(get_db),
):
    """Email a one-time code to the user's registered email address.

    The fallback for users who cannot reach their authenticator app.
    Requires the pending token the verify endpoint accepts, so the caller
    has already passed the password step; the address is the account's
    own (its user id), never one the caller supplies.  The emailed code
    is entered in the same verify step as a TOTP or backup code, is single
    use, and expires after 10 minutes; a new request replaces the
    previous code.

    Limits: the per-IP block of the password login applies, a locked
    account is refused, and the pending guard allows at most three codes
    per pending token, one a minute per token and per account.

    A pending token is only issued to an active, enrolled user who gave
    the right password, so telling that caller that the email could not
    be sent (503) reveals nothing they do not know.  The rare cases where
    the account changed after the password step (removed, deactivated,
    MFA turned off) still get the generic envelope.
    """
    client_ip, user_agent = _client_info(fastapi_request)
    pending = decode_mfa_pending_token(request.pending_token)
    jti = pending.get("jti") if pending else None
    if not jti:
        raise _challenge_expired()
    userid = str(pending.get("user_id"))
    _refuse_if_rate_limited(userid, client_ip, user_agent)
    _reserve_email_code(jti, userid, float(pending.get("expires", 0)))
    user = db.query(models.User).filter(models.User.userid == userid).first()

    if user and user.active:
        _refuse_if_account_locked(user, client_ip, user_agent)
        if _email_code_allowed(db, user):
            _send_email_code(db, user, fastapi_request, request.language)
        else:
            _audit(
                db,
                user,
                "MFA email-OTP request ignored (not enrolled or not allowed)",
                success=True,
                details={"reason": "not_enrolled"},
            )
            db.commit()

    return {
        "sent": True,
        "message": _(
            "If your account has MFA configured, an email with a "
            "verification code has been dispatched."
        ),
    }


# ---------------------------------------------------------------------
# Disable / status / regenerate
# ---------------------------------------------------------------------


@router.post("/api/auth/mfa/disable", dependencies=[Depends(JWTBearer())])
def mfa_disable(
    request: DisableRequest,
    fastapi_request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Disable MFA for the current user.  Requires the user's password
    so a stolen session token can't silently turn the second factor off;
    a wrong one counts toward the account lockout.
    """
    user = _get_user_or_404(db, current_user)
    _require_password(db, user, request.password, fastapi_request, "MFA disable")
    enrollment = mfa_service.get_enrollment(db, user.id)
    if enrollment is not None:
        db.delete(enrollment)
        # Every other session ends with the second factor (ROADMAP 28.5).
        session_state.revoke_user_sessions(user)
        db.commit()
    _audit(db, user, "MFA disabled", success=True)
    from backend.api.auth import reissue_session  # noqa: PLC0415

    return {
        "message": _("MFA disabled."),
        "enrolled": False,
        "Authorization": reissue_session(fastapi_request, response, user.userid),
    }


@router.get(
    "/api/auth/mfa/status",
    response_model=StatusResponse,
    dependencies=[Depends(JWTBearer())],
)
def mfa_status(
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Return the current user's MFA enrollment summary."""
    user = _get_user_or_404(db, current_user)
    enrollment = mfa_service.get_enrollment(db, user.id)
    settings = mfa_service.get_settings(db)
    if enrollment is None:
        return StatusResponse(
            enrolled=False,
            admin_required=settings.admin_required,
            grace_period_days=settings.grace_period_days,
        )
    return StatusResponse(
        enrolled=True,
        enrolled_at=(
            enrollment.enrolled_at.isoformat() if enrollment.enrolled_at else None
        ),
        last_used_at=(
            enrollment.last_used_at.isoformat() if enrollment.last_used_at else None
        ),
        last_used_method=enrollment.last_used_method,
        remaining_backup_codes=enrollment.remaining_backup_codes(),
        admin_required=settings.admin_required,
        grace_period_days=settings.grace_period_days,
    )


@router.post(
    "/api/auth/mfa/backup-codes/regenerate",
    response_model=EnrollCompleteResponse,
    dependencies=[Depends(JWTBearer())],
)
def regenerate_backup_codes(
    request: RegenerateRequest,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Issue a fresh set of backup codes (invalidates the old set).
    Requires a current TOTP code so an attacker with a stolen session
    can't silently swap the codes the legitimate user wrote down."""
    user = _get_user_or_404(db, current_user)
    enrollment = mfa_service.get_enrollment(db, user.id)
    if enrollment is None:
        raise HTTPException(
            status_code=400,
            detail=_("MFA is not enrolled for this account."),
        )
    settings = mfa_service.get_settings(db)
    if not mfa_service.verify_and_claim_totp(db, enrollment, request.code, settings):
        # Counts toward the account lockout, so a stolen session cannot
        # guess codes here without limit to swap the backup codes.
        login_security.record_failed_login_for_user(user, db)
        _audit(
            db,
            user,
            "MFA backup-code regen rejected",
            success=False,
            details={"reason": "invalid_totp_code"},
        )
        raise HTTPException(status_code=401, detail=_("Invalid TOTP code."))
    plaintext = mfa_service.generate_backup_codes(settings.backup_code_count)
    enrollment.backup_codes_hashed = mfa_service.hash_backup_codes(plaintext)
    db.commit()
    _audit(
        db,
        user,
        "MFA backup codes regenerated",
        success=True,
        details={"backup_code_count": len(plaintext)},
    )
    return EnrollCompleteResponse(
        backup_codes=plaintext,
        enrolled_at=(
            enrollment.enrolled_at.isoformat() if enrollment.enrolled_at else ""
        ),
    )


# ---------------------------------------------------------------------
# Admin settings
# ---------------------------------------------------------------------


@router.get("/api/settings/mfa", dependencies=[Depends(JWTBearer())])
def get_mfa_settings(
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),  # pylint: disable=unused-argument
):
    """Return the singleton MFA settings row.  Visible to any
    authenticated user so the login UI / profile page can read the
    issuer name + grace policy without an admin role."""
    return mfa_service.get_settings(db).to_dict()


@router.put("/api/settings/mfa", dependencies=[Depends(JWTBearer())])
def update_mfa_settings(
    request: MfaSettingsRequest = Body(...),
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """Update the singleton MFA settings.  Admin-only.

    The list of fields is a controlled subset -- we don't expose
    ``updated_at`` or ``updated_by`` to the request schema.
    """
    user = _get_user_or_404(db, current_user)
    if not _user_has_role(db, user, SecurityRoles.EDIT_USER_SECURITY_ROLES):
        raise HTTPException(
            status_code=403,
            detail=_("Editing MFA settings requires admin privileges."),
        )
    settings = mfa_service.get_settings(db)
    # If we got the transient fallback row, persist it before mutating.
    if settings not in db:
        db.add(settings)
    if request.issuer_name is not None:
        settings.issuer_name = request.issuer_name
    if request.totp_digits is not None:
        settings.totp_digits = request.totp_digits
    if request.totp_period_seconds is not None:
        settings.totp_period_seconds = request.totp_period_seconds
    if request.backup_code_count is not None:
        settings.backup_code_count = request.backup_code_count
    if request.admin_required is not None:
        settings.admin_required = request.admin_required
    if request.grace_period_days is not None:
        settings.grace_period_days = request.grace_period_days
    settings.updated_by = user.id
    db.commit()
    db.refresh(settings)
    _audit(db, user, "MFA settings updated", success=True)
    return settings.to_dict()


def _user_has_role(db: Session, user: models.User, role: SecurityRoles) -> bool:
    """Return True if ``user`` has the given role.  Mirrors the per-user
    role-cache pattern used elsewhere in the codebase."""
    return load_user_roles(db, user.id).has_role(role)
