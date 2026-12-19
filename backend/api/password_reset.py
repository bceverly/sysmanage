# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module provides password reset functionality for the SysManage server.
"""

import socket
from datetime import datetime, timedelta, timezone
from typing import Optional

from argon2 import PasswordHasher
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import sessionmaker

from backend.api.error_constants import error_user_not_found
from backend.auth import session_state
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.config import config
from backend.config.public_url import build_public_base_url
from backend.i18n import _, request_language
from backend.persistence import db, models
from backend.security import link_tokens
from backend.security.client_address import request_client_address
from backend.security.roles import SecurityRoles
from backend.services import account_emails
from backend.services.email_service import email_service
from backend.services.tenant_directory import resolve_tenant_for_email
from backend.services.user_language import first_language
from backend.utils.password_policy import password_policy

router = APIRouter()  # Public routes (no authentication)
admin_router = APIRouter()  # Admin routes (require authentication)
argon2_hasher = PasswordHasher()


class ForgotPasswordRequest(BaseModel):
    """Request model for forgot password functionality."""

    email: EmailStr


class ResetPasswordRequest(BaseModel):
    """Request model for password reset functionality."""

    token: str
    password: str
    confirm_password: str


class TokenCheckRequest(BaseModel):
    """Body of POST /validate-reset-token: the token stays out of the URL."""

    token: str


class PasswordResetResponse(BaseModel):
    """Response model for password reset operations."""

    success: bool
    message: str


def generate_reset_token() -> str:
    """Generate a secure password reset token (256 random bits)."""
    return link_tokens.new_token()[0]


def create_password_reset_token(user_id: str, session) -> str:
    """Create a password reset token for a user and return its plaintext.

    Only the token's keyed digest is stored (ROADMAP 28.5): the plaintext goes in
    the email and nowhere else.  A user has one live reset link at a time:
    asking again ends the earlier ones."""
    token = generate_reset_token()
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    session.query(models.PasswordResetToken).filter(
        models.PasswordResetToken.user_id == user_id,
        models.PasswordResetToken.used_at.is_(None),
    ).update({models.PasswordResetToken.used_at: now}, synchronize_session=False)

    reset_token = models.PasswordResetToken(
        user_id=user_id,
        token=link_tokens.digest(token),
        created_at=now,
        # Set expiration (24 hours from now)
        expires_at=now + timedelta(hours=24),
        used_at=None,
    )

    session.add(reset_token)
    session.commit()

    return token


def get_valid_reset_token(token: str, session) -> Optional[models.PasswordResetToken]:
    """Get a valid password reset token (looked up by its digest)."""
    reset_token = (
        session.query(models.PasswordResetToken)
        .filter(
            models.PasswordResetToken.token.in_(link_tokens.lookup_forms(token)),
            models.PasswordResetToken.used_at.is_(None),
            models.PasswordResetToken.expires_at
            > datetime.now(timezone.utc).replace(tzinfo=None),
        )
        .first()
    )

    return reset_token


def _refuse_if_throttled(window, key: str) -> None:
    if not window.allow(key):
        raise HTTPException(
            status_code=429,
            detail=_("Too many requests. Please try again later."),
        )


def get_dynamic_hostname():
    """Get the best available hostname for URL generation, similar to CORS logic."""
    # First try to get FQDN
    try:
        fqdn = socket.getfqdn()
        if fqdn and fqdn != "localhost" and "." in fqdn:
            return fqdn
    except Exception:  # nosec B110
        pass

    # Fall back to hostname if FQDN isn't available
    try:
        hostname = socket.gethostname()
        if hostname and hostname != "localhost":
            return hostname
    except Exception:  # nosec B110
        pass

    # Final fallback to localhost
    return "localhost"


def _send_account_email(
    kind: str, user_email: str, url: str, language: Optional[str]
) -> bool:
    """Send one account email (backend/services/account_emails.py) to
    ``user_email`` in ``language`` (None: the server's)."""
    templates = config.get_config().get("email", {}).get("templates", {})
    subject, body, html_body = account_emails.compose(kind, url, language, templates)
    return email_service.send_email(
        to_addresses=[user_email],
        subject=subject,
        body=body,
        html_body=html_body,
        # Pre-auth send (no request tenant): scope to the recipient's tenant by
        # email domain when multi-tenancy is on; None -> server scope.
        tenant_id=resolve_tenant_for_email(user_email),
    )


def send_password_reset_email(
    user_email: str,
    reset_token: str,
    request: Request,  # pylint: disable=unused-argument
    language: Optional[str] = None,
) -> bool:
    """Send password reset email to user, in ``language`` (None: the
    request's language, else the server's)."""
    if not email_service.is_enabled():
        return False
    # One builder for every externally-visible link: see
    # backend/config/public_url.py for why three hand-rolled copies were wrong.
    base_url = build_public_base_url(config.get_config(), get_dynamic_hostname)
    return _send_account_email(
        "password_reset",
        user_email,
        f"{base_url}/reset-password#token={reset_token}",
        language or request_language(),
    )


def send_initial_setup_email(
    user_email: str,
    setup_token: str,
    _request: Request,  # NOSONAR
    language: Optional[str] = None,
) -> bool:
    """Send initial password setup email to new user, in ``language``
    (None: the request's language, else the server's)."""
    if not email_service.is_enabled():
        return False
    base_url = build_public_base_url(config.get_config(), get_dynamic_hostname)
    return _send_account_email(
        "initial_setup",
        user_email,
        f"{base_url}/reset-password#token={setup_token}",
        language or request_language(),
    )


# nosemgrep: sysmanage-route-without-auth -- same answer for any address
@router.post("/forgot-password")
def forgot_password(
    request_data: ForgotPasswordRequest, request: Request
) -> PasswordResetResponse:
    """
    Handle forgot password requests by sending a password reset email.

    Note: For security reasons, we don't reveal whether the email exists or not.
    Throttled per client address and per address asked about (429).
    """
    _refuse_if_throttled(link_tokens.FORGOT_PER_CLIENT, request_client_address(request))
    _refuse_if_throttled(
        link_tokens.FORGOT_PER_ACCOUNT, str(request_data.email).strip().lower()
    )
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    with session_local() as session:
        # Look for user by email
        user = (
            session.query(models.User)
            .filter(models.User.userid == request_data.email)
            .first()
        )

        if user:
            # User exists - create reset token and send email
            reset_token = create_password_reset_token(user.id, session)

            # Send reset email
            # The person asking is the reader: their page's language first.
            email_sent = send_password_reset_email(
                str(user.userid),
                reset_token,
                request,
                first_language(request_language(), user.preferred_language),
            )

            if not email_sent:
                # Email service failed, but don't reveal this to the user
                pass

    # Always return success message for security (don't reveal if email exists)
    return PasswordResetResponse(
        success=True,
        message=_(
            "If an account with that email exists, a password reset link has been sent."
        ),
    )


# nosemgrep: sysmanage-route-without-auth -- the reset token is the credential
@router.post("/reset-password")
def reset_password(
    request_data: ResetPasswordRequest, request: Request
) -> PasswordResetResponse:
    """
    Handle password reset using a valid token.

    The new password must meet the password policy, as any other password
    does.  Every session the account held ends, and the failed-login count
    and lockout are cleared: the link proves the address.
    """
    _refuse_if_throttled(
        link_tokens.TOKEN_CHECKS_PER_CLIENT, request_client_address(request)
    )
    # Validate password confirmation
    if request_data.password != request_data.confirm_password:
        raise HTTPException(status_code=400, detail=_("Passwords do not match"))

    # Basic password validation
    if len(request_data.password) < 8:
        raise HTTPException(
            status_code=400, detail=_("Password must be at least 8 characters long")
        )

    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    with session_local() as session:
        # Get and validate reset token
        reset_token = get_valid_reset_token(request_data.token, session)

        if not reset_token:
            raise HTTPException(
                status_code=400, detail=_("Invalid or expired password reset token")
            )

        # Get the user
        user = session.query(models.User).get(reset_token.user_id)
        if not user:
            raise HTTPException(status_code=400, detail=error_user_not_found())

        is_valid, problems = password_policy.validate_password(
            request_data.password, user.userid
        )
        if not is_valid:
            raise HTTPException(status_code=400, detail="; ".join(problems))

        # Hash the new password
        hashed_password = argon2_hasher.hash(request_data.password)

        # Update user password
        user.hashed_password = hashed_password
        user.failed_login_attempts = 0
        # A reset ends a lockout from failed sign-ins, never an
        # administrator's lock (Lock User): that one only an administrator
        # lifts (ROADMAP 28.5).
        if not user.locked_by_admin:
            user.is_locked = False
            user.locked_at = None
        session_state.revoke_user_sessions(user)

        # Mark token as used
        reset_token.used_at = datetime.now(timezone.utc).replace(tzinfo=None)

        session.commit()

    return PasswordResetResponse(
        success=True,
        message=_(
            "Your password has been successfully reset. You can now log in with your new password."
        ),
    )


# nosemgrep: sysmanage-route-without-auth -- the reset token is the credential
@router.post("/validate-reset-token")
def validate_reset_token(
    body: TokenCheckRequest, request: Request
) -> PasswordResetResponse:
    """
    Validate a password reset token without using it.  The token is in the
    body, never the URL (ROADMAP 28.5: a URL lands in access logs).
    """
    _refuse_if_throttled(
        link_tokens.TOKEN_CHECKS_PER_CLIENT, request_client_address(request)
    )
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    with session_local() as session:
        reset_token = get_valid_reset_token(body.token, session)

        if not reset_token:
            raise HTTPException(
                status_code=400, detail=_("Invalid or expired password reset token")
            )

    return PasswordResetResponse(success=True, message=_("Token is valid"))


@admin_router.post(
    "/admin/reset-user-password/{user_id}", dependencies=[Depends(JWTBearer())]
)
def admin_reset_user_password(
    user_id: str, request: Request, current_user: str = Depends(get_current_user)
) -> PasswordResetResponse:
    """
    Admin endpoint to trigger password reset for a specific user.
    This is for use from the user details page.
    """
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    with session_local() as session:
        # Check if user has permission to reset user passwords
        auth_user = (
            session.query(models.User)
            .filter(models.User.userid == current_user)
            .first()
        )
        if not auth_user:
            raise HTTPException(status_code=401, detail=error_user_not_found())

        if auth_user._role_cache is None:
            auth_user.load_role_cache(session)

        if not auth_user.has_role(SecurityRoles.RESET_USER_PASSWORD):
            raise HTTPException(
                status_code=403,
                detail=_("Permission denied: RESET_USER_PASSWORD role required"),
            )

        # Get the user
        user = session.query(models.User).get(user_id)
        if not user:
            raise HTTPException(status_code=404, detail=error_user_not_found())

        # Create reset token
        reset_token = create_password_reset_token(user.id, session)

        # Send reset email
        # An administrator asked; the reader is the user: their language first.
        email_sent = send_password_reset_email(
            str(user.userid),
            reset_token,
            request,
            first_language(user.preferred_language, request_language()),
        )

        if not email_sent:
            raise HTTPException(
                status_code=500,
                detail=_(
                    "Failed to send password reset email. Please check email configuration."
                ),
            )

    return PasswordResetResponse(
        success=True,
        message=_("Password reset email has been sent to {email}").format(
            email=user.userid
        ),
    )
