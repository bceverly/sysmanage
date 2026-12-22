# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module provides the necessary function to support login to the SysManage
server.
"""

import hmac
from datetime import datetime, timedelta, timezone
from typing import Optional

from argon2 import PasswordHasher
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr
from sqlalchemy.orm import sessionmaker

from backend.api.api_keys import forbid_api_key_auth
from backend.auth import session_state
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.auth.auth_handler import (
    TOKEN_REFRESH,
    decode_jwt,
    sign_jwt,
    sign_mfa_pending_token,
    sign_refresh_token,
    sign_session,
)
from backend.config import config
from backend.config.install_secrets import is_placeholder
from backend.i18n import _
from backend.persistence import db, models
from backend.security.login_security import login_security
from backend.services import mfa_service, passkey_policy, registry_service
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.utils.verbosity_logger import get_logger

argon2_hasher = PasswordHasher()

logger = get_logger(__name__)

router = APIRouter()


def _invalid_credentials_error() -> HTTPException:
    """The single source of truth for the generic-401 used on every
    auth-failure path (unknown user, wrong password, inactive account,
    rate-limit miss, etc.).  Returning the same wording from every
    branch is a deliberate security choice -- leaking which input was
    wrong helps account enumeration.

    Kept as a function rather than a module-level constant so the
    ``_(...)`` call site sees a string literal at extraction time;
    babel/gettext can't pull strings out of variable references."""
    return HTTPException(status_code=401, detail=_("Invalid username or password"))


def _is_secure_cookie_enabled(the_config):
    """Determine if secure cookies should be used based on config."""
    cert_file = the_config.get("api", {}).get("certFile")
    return cert_file is not None and len(cert_file) > 0


def _set_refresh_cookie(response, refresh_token, jwt_refresh_timeout, is_secure):
    """Set the refresh token cookie on the response.

    The cookie's Domain attribute comes from the ``cookie_domain`` server
    setting (DB-backed, with a ``security.cookie_domain`` YAML fallback -- Phase
    13.1.H). If unset (the default), the Domain attribute is omitted entirely
    and the cookie is scoped to the host that
    served the response -- RFC 6265's default behavior, and what most
    deployments want. Setting an explicit domain that doesn't match the
    request host (e.g. hard-coding 'sysmanage.org' on a localhost dev box)
    causes RFC-compliant clients to reject the cookie outright; this used
    to produce 'invalid cookie' errors in local load testing and against
    any non-sysmanage.org deployment.
    """
    cookie_domain = config.get_cookie_domain()
    response.set_cookie(
        key="refresh_token",
        value=refresh_token,
        expires=datetime.now(timezone.utc) + timedelta(seconds=jwt_refresh_timeout),
        path="/",
        domain=cookie_domain,
        secure=is_secure,
        httponly=True,
        samesite="strict" if is_secure else "lax",
    )


def _log_login_attempt(
    session, user_id, username, success, client_ip, user_agent, error_msg=None
):
    """Log a login attempt to the audit log."""
    AuditService.log(
        db=session,
        user_id=user_id,
        username=username,
        action_type=ActionType.LOGIN,
        entity_type=EntityType.USER,
        entity_id=str(user_id) if user_id else None,
        entity_name=username,
        description=f"{'Successful' if success else 'Failed'} login attempt for user {username}"
        + (f" - {error_msg}" if error_msg and not success else ""),
        result=Result.SUCCESS if success else Result.FAILURE,
        error_message=error_msg if not success else None,
        ip_address=client_ip,
        user_agent=user_agent,
    )


class UserLogin(BaseModel):
    """
    This class represents the JSON payload to the /login POST request.
    """

    userid: EmailStr
    password: str


# nosemgrep: sysmanage-route-without-auth -- the password login itself
@router.post("/login")
def login(login_data: UserLogin, request: Request, response: Response):  # NOSONAR
    """
    This function provides login ability to the SysManage server with enhanced security.
    """
    # Get client information for security logging
    client_ip = request.client.host if request.client else "unknown"
    user_agent = request.headers.get("user-agent", "unknown")

    # Validate login attempt against security policies
    is_allowed, reason = login_security.validate_login_attempt(
        str(login_data.userid), client_ip
    )
    if not is_allowed:
        login_security.record_failed_login(
            str(login_data.userid), client_ip, user_agent
        )
        # `reason` is one of the rate-limit messages returned by
        # LoginSecurityValidator.validate_login_attempt(); each is marked N_()
        # at its definition there, so the text IS in the catalog.
        # i18n: dynamic -- resolved from N_()-marked constants in login_security
        raise HTTPException(status_code=429, detail=_(reason))

    the_config = config.get_config()
    db.get_db()
    jwt_refresh_timeout = config.get_jwt_refresh_timeout()
    is_secure = _is_secure_cookie_enabled(the_config)

    # Get the SQLAlchemy session
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    # Try admin credentials first
    admin_result = _try_admin_login(
        login_data,
        the_config,
        session_local,
        client_ip,
        user_agent,
        response,
        jwt_refresh_timeout,
        is_secure,
    )
    if admin_result:
        return admin_result

    # Try database user authentication
    with session_local() as session:
        user = (
            session.query(models.User)
            .filter(models.User.userid == login_data.userid)
            .first()
        )

        if user:
            return _authenticate_db_user(
                user,
                login_data,
                session,
                the_config,
                client_ip,
                user_agent,
                response,
                jwt_refresh_timeout,
                is_secure,
            )

        # User not found - still record failed attempt for security
        login_security.record_failed_login(
            str(login_data.userid), client_ip, user_agent
        )

    raise _invalid_credentials_error()


def _try_admin_login(
    login_data,
    the_config,
    session_local,
    client_ip,
    user_agent,
    response,
    jwt_refresh_timeout,
    is_secure,
):
    """Try to authenticate using the recovery (config) admin credentials.

    Phase 13.1.H: the recovery *userid* is a bootstrap identifier that stays in
    ``sysmanage.yaml`` (it must resolve even with the DB/vault down), but the
    recovery *password* is a secret read from OpenBAO (``config.get_admin_password``),
    falling back to the YAML value during the migration window -- so the recovery
    credential is no longer required to sit in plaintext YAML.
    """
    admin_userid = the_config.get("security", {}).get("admin_userid")
    admin_password = config.get_admin_password()

    if not (admin_userid and admin_password and login_data.userid == admin_userid):
        return None

    # Lucky 13 #12 (CWE-259): a shipped placeholder or well-known password is
    # never a credential, even when it is still in the file (installers now
    # generate one; see backend/config/install_secrets.py).
    if is_placeholder(admin_password):
        logger.error(
            "Recovery admin login refused: security.admin_password is a default "
            "or placeholder value. Set a real password in the configuration."
        )
        return None

    if not hmac.compare_digest(
        str(login_data.password).encode("utf-8"), str(admin_password).encode("utf-8")
    ):
        login_security.record_failed_login(
            str(login_data.userid), client_ip, user_agent
        )
        with session_local() as audit_session:
            _log_login_attempt(
                audit_session,
                None,
                str(login_data.userid),
                False,
                client_ip,
                user_agent,
                "Invalid password",
            )
        return None

    # Successful admin login
    login_security.record_successful_login(
        str(login_data.userid), client_ip, user_agent
    )
    with session_local() as audit_session:
        _log_login_attempt(
            audit_session, None, str(login_data.userid), True, client_ip, user_agent
        )

    # Land the user in their default tenant (multi-tenancy); None = server scope.
    default_tenant = _default_tenant_id_for_user(login_data.userid)
    auth_token, refresh_token = sign_session(
        login_data.userid, tenant_id=default_tenant
    )
    _set_refresh_cookie(response, refresh_token, jwt_refresh_timeout, is_secure)
    return {"Authorization": auth_token}


def _idp_fallback_allowed(session) -> bool:
    """Whether the IdP settings let a declined user fall back to the local password."""
    idp_settings = (
        session.query(models.ExternalIdpSettings)
        .filter(models.ExternalIdpSettings.id == models.SINGLETON_IDP_SETTINGS_ID)
        .first()
    )
    return bool(idp_settings and idp_settings.local_account_fallback)


def _first_factor_failed(user, login_data, session) -> bool:
    """True when the password (or external IdP) check rejects the login."""
    # Phase 10.5 -- external IdP path.  Users with a non-NULL
    # ``external_idp_provider_id`` authenticate against the directory
    # via the Pro+ ``external_idp_engine``.  Three outcomes:
    #   * engine accepts → skip Argon2, proceed to the post-password
    #     branch (MFA challenge / session token / etc.)
    #   * engine declines AND ``local_account_fallback`` disabled →
    #     reject with the usual lockout-counter increment.
    #   * engine declines but fallback enabled, OR engine not loaded →
    #     fall through to local Argon2 verify (break-glass).
    if getattr(user, "external_idp_provider_id", None):
        idp_outcome = _try_external_idp_auth(user, login_data, session)
        if idp_outcome is True:
            return False
        if idp_outcome is False and not _idp_fallback_allowed(session):
            return True
        # else idp_outcome is None → engine not loaded; fall through.

    # Verify password (skipped when external IdP already accepted).
    return not _password_matches(user, login_data.password)


def _password_matches(user, password) -> bool:
    """True only when Argon2 verifies the password; any error is a mismatch."""
    try:
        argon2_hasher.verify(user.hashed_password, password)
    except Exception:  # catches argon2 verification failures
        return False
    return True


def _authenticate_db_user(  # NOSONAR
    user,
    login_data,
    session,
    _the_config,  # noqa: ARG001 - kept for API consistency with _try_admin_login
    client_ip,
    user_agent,
    response,
    jwt_refresh_timeout,
    is_secure,
):
    """Authenticate a user from the database."""
    # Reject inactive accounts before any lockout / password work.  We
    # respond with the same generic 401 + "Invalid username or password"
    # message used for wrong-password and unknown-user paths so an
    # attacker cannot probe whether a given userid exists-but-disabled
    # vs. doesn't-exist.  The audit trail still records the disabled
    # account login attempt for the operator.
    if not user.active:
        login_security.record_failed_login(
            str(login_data.userid), client_ip, user_agent
        )
        _log_login_attempt(
            session,
            user.id,
            str(login_data.userid),
            False,
            client_ip,
            user_agent,
            "Account is inactive",
        )
        raise _invalid_credentials_error()

    # Check if user account is locked
    if login_security.is_user_account_locked(user):
        login_security.record_failed_login(
            str(login_data.userid), client_ip, user_agent
        )
        raise HTTPException(
            status_code=423,
            detail=_("Account is locked due to too many failed login attempts"),
        )

    if _first_factor_failed(user, login_data, session):
        return _handle_failed_password(user, login_data, session, client_ip, user_agent)

    # Password OK from here on -- but a second factor may still gate
    # the actual session token.  Four branches:
    #
    #   a) The phishing-resistant requirement covers the user, who has
    #      no passkey and is past the grace period -> refused (403).
    #   b) User has a second factor (authenticator app or passkey) ->
    #      issue a short-lived ``mfa_pending`` token; the client follows
    #      up with /api/auth/mfa/verify or /api/auth/mfa/passkey/verify.
    #   c) Admin required MFA AND user is past the grace period ->
    #      refuse with a structured error so the UI can prompt enroll.
    #   d) Otherwise (no second factor, no policy gate) -> issue a real
    #      session token, matching pre-Phase-10.3 behavior.
    gate = passkey_policy.login_gate(session, user)
    if gate.refuse:
        _refuse_passkey_required(session, user, login_data, client_ip, user_agent)
    if gate.mfa_required:
        # Record the password-OK event before issuing the pending token
        # so the audit log shows where the second factor came in.
        _log_login_attempt(
            session,
            user.id,
            str(login_data.userid),
            True,
            client_ip,
            user_agent,
            error_msg="MFA challenge issued",
        )
        # The failed-attempt counters (per IP and per account) are NOT
        # reset here: the login is not done until the second factor
        # clears, and resetting them would let someone who knows the
        # password guess codes forever by logging in again between
        # guesses.  /api/auth/mfa/verify resets them on success.
        session.commit()
        return {
            "mfa_required": True,
            "pending_token": sign_mfa_pending_token(login_data.userid),
            # What the second step offers, passkey first.
            "methods": gate.methods,
        }

    mfa_settings = mfa_service.get_settings(session)
    if mfa_settings.admin_required:
        grace_cutoff = user.created_at + timedelta(days=mfa_settings.grace_period_days)
        if datetime.now(timezone.utc).replace(tzinfo=None) > grace_cutoff:
            _log_login_attempt(
                session,
                user.id,
                str(login_data.userid),
                False,
                client_ip,
                user_agent,
                error_msg="MFA enrollment required (grace period expired)",
            )
            session.commit()
            raise HTTPException(
                status_code=403,
                detail=_(
                    "Multi-factor authentication is required for this account. "
                    "Please enroll from your profile page before signing in."
                ),
            )

    # Successful login (no MFA enrolled, or admin-required policy hasn't
    # passed the grace cutoff yet).
    login_security.record_successful_login(
        str(login_data.userid), client_ip, user_agent
    )
    login_security.reset_failed_login_attempts(user, session)
    user.last_access = datetime.now(timezone.utc).replace(tzinfo=None)
    session.commit()

    _log_login_attempt(
        session, user.id, str(login_data.userid), True, client_ip, user_agent
    )

    # Land the user in their default tenant (multi-tenancy); None = server scope.
    default_tenant = _default_tenant_id_for_user(login_data.userid)
    auth_token, refresh_token = sign_session(
        login_data.userid, tenant_id=default_tenant
    )
    _set_refresh_cookie(response, refresh_token, jwt_refresh_timeout, is_secure)
    return {"Authorization": auth_token}


def _refuse_passkey_required(session, user, login_data, client_ip, user_agent):
    """The phishing-resistant requirement's refusal (see passkey_policy)."""
    _log_login_attempt(
        session,
        user.id,
        str(login_data.userid),
        False,
        client_ip,
        user_agent,
        error_msg="Passkey required (grace period expired)",
    )
    session.commit()
    refusal = HTTPException(
        status_code=403,
        detail=_(
            "This account must sign in with a passkey, and none is registered. "
            "Ask an administrator to extend the grace period or to help you "
            "register one."
        ),
    )
    refusal.reason = passkey_policy.REFUSE_PASSKEY_REQUIRED
    raise refusal


def _try_external_idp_auth(user, login_data, session):
    """Authenticate ``user`` against their configured external IdP.

    Returns ``True`` when the engine accepts the password (LDAP bind
    succeeded), ``False`` when it declines, ``None`` when the engine
    isn't loaded (caller falls back to local Argon2).

    Currently only handles LDAP -- OIDC users go through the
    /api/auth/oidc/{provider}/callback endpoint, not the password
    login form.
    """
    # pylint: disable=import-outside-toplevel
    from backend.licensing.module_loader import module_loader

    engine = module_loader.get_module("external_idp_engine")
    if engine is None:
        return None
    provider = (
        session.query(models.ExternalIdpProvider)
        .filter(models.ExternalIdpProvider.id == user.external_idp_provider_id)
        .first()
    )
    if not provider or not provider.enabled or provider.type != "ldap":
        return None
    config = provider.to_dict()
    # Resolve bind password from Vault before passing to the engine.
    from backend.api.external_idp import (  # pylint: disable=import-outside-toplevel
        _resolve_secret,
    )

    config["ldap_bind_password"] = _resolve_secret(
        provider.ldap_bind_password_secret_id
    )
    try:
        result = engine.authenticate_ldap(
            config, str(login_data.userid), login_data.password
        )
    except Exception:  # pylint: disable=broad-exception-caught
        # Engine raised -- treat as decline so the local fallback can
        # kick in if the operator has it enabled.
        return False
    return bool(result.get("success"))


def _handle_failed_password(user, login_data, session, client_ip, user_agent):
    """Handle failed password verification."""
    login_security.record_failed_login(str(login_data.userid), client_ip, user_agent)
    account_locked = login_security.record_failed_login_for_user(user, session)

    error_suffix = " - account locked" if account_locked else ""
    _log_login_attempt(
        session,
        user.id,
        str(login_data.userid),
        False,
        client_ip,
        user_agent,
        f"Invalid password{error_suffix}",
    )

    if account_locked:
        raise HTTPException(
            status_code=423,
            detail=_("Account locked due to too many failed login attempts"),
        )

    raise _invalid_credentials_error()


# nosemgrep: sysmanage-route-without-auth -- refresh-token cookie checked (decode_jwt)
@router.post("/refresh")
def refresh(request: Request):
    """
    This API call looks for refresh token passed in the cookies of the
    request as an http_only cookie (inaccessible to the client).  If present,
    a new JWT Authentication token will be generated and returned.  If not,
    then a 403 - Forbidden error will be returned, forcing the client to
    re-authenticate via a user-managed login.
    """
    refresh_token = (request.cookies or {}).get("refresh_token")
    token_dict = (
        decode_jwt(refresh_token, kind=TOKEN_REFRESH) if refresh_token else None
    )
    # Only a refresh token of a live session (not signed out, the account
    # still active, its password not changed since) mints an access token.
    if token_dict and session_state.session_is_live(token_dict):
        # The new access token keeps the sign-in's id (so signing out ends
        # both) and its active tenant (13.1.B; None in single-tenant mode).
        new_token = sign_jwt(
            token_dict["user_id"],
            tenant_id=token_dict.get("tenant_id"),
            sid=token_dict.get("sid"),
        )
        return {"Authorization": new_token}

    raise HTTPException(status_code=403, detail=_("Invalid or missing refresh token"))


def reissue_session(request: Request, response: Response, userid: str) -> str:
    """A new sign-in for the caller, after its other sessions were revoked
    (its own password change): the refresh cookie is replaced and the new
    access token returned, keeping the active tenant.  The console's next
    401 refreshes with the new cookie, so the user stays signed in."""
    tenant_id = _bearer_claims(request).get("tenant_id")
    access_token, refresh_token = sign_session(userid, tenant_id=tenant_id)
    _set_refresh_cookie(
        response,
        refresh_token,
        config.get_jwt_refresh_timeout(),
        _is_secure_cookie_enabled(config.get_config()),
    )
    return access_token


def _bearer_claims(request: Request) -> dict:
    """The claims of the session token the request carries ({} for none or
    an API key)."""
    auth = request.headers.get("Authorization", "")
    if not isinstance(auth, str) or not auth.startswith("Bearer "):
        return {}
    return decode_jwt(auth[len("Bearer ") :]) or {}


class SwitchAccountRequest(BaseModel):
    """Body for ``POST /api/auth/switch-account``.

    ``tenant_id`` may be null/empty to clear the active tenant and return to
    server scope ("No tenant").
    """

    tenant_id: Optional[str] = None


def _open_registry_session():
    """Open a session on the registry partition (late import avoids cycles)."""
    from backend.persistence.partitions import (  # noqa: PLC0415
        PARTITION_REGISTRY,
        get_sessionmaker,
    )

    return get_sessionmaker(partition=PARTITION_REGISTRY)()


def _bootstrap_user_session():
    """A session on the server-global (bootstrap) DB where ``user`` lives."""
    return sessionmaker(autocommit=False, autoflush=False, bind=db.get_engine())()


def _get_user_last_tenant(userid: str) -> Optional[str]:
    """The user's stored sticky tenant id (or ``None``).  Best-effort."""
    session = _bootstrap_user_session()
    try:
        user = session.query(models.User).filter(models.User.userid == userid).first()
        return str(user.last_tenant_id) if user and user.last_tenant_id else None
    finally:
        session.close()


def _set_user_last_tenant(userid: str, tenant_id: Optional[str]) -> None:
    """Persist the user's sticky tenant id.  Best-effort; never raises, so a
    sticky-tenant write can't break login or account switching."""
    try:
        session = _bootstrap_user_session()
        try:
            user = (
                session.query(models.User).filter(models.User.userid == userid).first()
            )
            if user is not None:
                user.last_tenant_id = tenant_id
                session.commit()
        finally:
            session.close()
    except Exception:  # noqa: BLE001 - a sticky write must never break auth
        pass


def _default_tenant_id_for_user(userid: str) -> Optional[str]:
    """Resolve the tenant a user should land in at login (multi-tenancy only).

    Sticky last-tenant: prefer the user's stored ``last_tenant_id`` when it is
    still a live grant; otherwise the ``is_default`` grant, else the user's
    first grant -- so a user with any tenant access lands *inside* a tenant after
    login instead of the bare "no tenant" server scope.  The landed tenant is
    written back to ``User.last_tenant_id`` so it is populated on first login
    and self-heals if a previously-stored tenant is later revoked.  Returns
    ``None`` when multi-tenancy is off, the principal isn't a registry identity,
    or has no grants (e.g. the control-plane operator) -- those keep server
    scope.  Best-effort: any failure yields ``None`` so login never breaks.
    """
    if not config.is_multitenancy_enabled():
        return None
    try:
        from backend.services import registry_service  # noqa: PLC0415

        session = _open_registry_session()
        try:
            registry_user_id = registry_service.resolve_registry_user_id(
                session, userid
            )
            if registry_user_id is None:
                return None
            grants = registry_service.list_user_grants(session, registry_user_id)
            if not grants:
                return None
            stored = _get_user_last_tenant(userid)
            if stored and registry_service.has_active_grant(
                session, registry_user_id, stored
            ):
                chosen = stored
            else:
                chosen = str(
                    next((g for g in grants if g.is_default), grants[0]).tenant_id
                )
            # Keep the sticky current: populate on first login, heal on revoke.
            if chosen and stored != chosen:
                _set_user_last_tenant(userid, chosen)
            return chosen
        finally:
            session.close()
    except Exception:  # noqa: BLE001 - login must never fail on tenant resolution
        return None


@router.get("/auth/accounts", dependencies=[Depends(JWTBearer())])
def list_accounts(current_user: str = Depends(get_current_user)):
    """List the tenants the current user can switch to (their live grants).

    Multi-tenancy only -- returns 400 when the feature is disabled.
    """
    if not config.is_multitenancy_enabled():
        raise HTTPException(status_code=400, detail=_("Multi-tenancy is not enabled."))

    from backend.persistence.models.tenancy import RegistryTenant  # noqa: PLC0415

    session = _open_registry_session()
    try:
        # The JWT principal is the login email; grants key on registry_user.id.
        registry_user_id = registry_service.resolve_registry_user_id(
            session, current_user
        )
        if registry_user_id is None:
            return {"accounts": [], "total": 0}
        grants = registry_service.list_user_grants(session, registry_user_id)
        accounts = []
        for grant in grants:
            tenant = (
                session.query(RegistryTenant)
                .filter(RegistryTenant.id == grant.tenant_id)
                .first()
            )
            if tenant:
                accounts.append(
                    {
                        "tenant_id": str(tenant.id),
                        "name": tenant.name,
                        "slug": tenant.slug,
                        "role": grant.role,
                        "is_default": grant.is_default,
                    }
                )
        return {"accounts": accounts, "total": len(accounts)}
    finally:
        session.close()


@router.post(
    "/auth/switch-account",
    dependencies=[Depends(JWTBearer()), Depends(forbid_api_key_auth)],
)
def switch_account(
    payload: SwitchAccountRequest,
    request: Request,
    response: Response,
    current_user: str = Depends(get_current_user),
):
    """Switch the active tenant and re-mint the token to carry it.

    Verifies the caller holds a live grant to the requested tenant before
    re-minting both the access token and the refresh cookie with the new
    ``tenant_id``.  Multi-tenancy only (400 when disabled).
    """
    if not config.is_multitenancy_enabled():
        raise HTTPException(status_code=400, detail=_("Multi-tenancy is not enabled."))

    # Empty tenant_id → clear the active tenant (return to server scope).  No
    # grant needed to *leave* a tenant.
    target_tenant = payload.tenant_id or None
    if target_tenant is not None:
        session = _open_registry_session()
        try:
            registry_user_id = registry_service.resolve_registry_user_id(
                session, current_user
            )
            if registry_user_id is None or not registry_service.has_active_grant(
                session, registry_user_id, target_tenant
            ):
                raise HTTPException(
                    status_code=403,
                    detail=_("You do not have access to the selected account."),
                )
        finally:
            session.close()
        # Remember this as the user's sticky tenant so their next login lands
        # here.  Only real tenants are remembered -- switching to server scope
        # (target_tenant is None) leaves the previous sticky untouched.
        _set_user_last_tenant(current_user, target_tenant)

    the_config = config.get_config()
    jwt_refresh_timeout = config.get_jwt_refresh_timeout()
    is_secure = _is_secure_cookie_enabled(the_config)

    # The same sign-in, now in another tenant: it keeps its id, so signing
    # out still ends it.  (An API key cannot switch: it would mint a session.)
    sid = _bearer_claims(request).get("sid")
    refresh_token = sign_refresh_token(current_user, tenant_id=target_tenant, sid=sid)
    _set_refresh_cookie(response, refresh_token, jwt_refresh_timeout, is_secure)
    return {"Authorization": sign_jwt(current_user, tenant_id=target_tenant, sid=sid)}


@router.post("/logout", dependencies=[Depends(JWTBearer())])
def logout(
    request: Request,
    response: Response,
    current_user: str = Depends(get_current_user),
):
    """Sign out: the session's access and refresh tokens stop working at
    once (ROADMAP 28.5; before, logout only wrote the audit entry and the
    tokens kept working until they expired), and the refresh cookie is
    removed."""
    # Get client information for audit logging
    client_ip = request.client.host if request.client else "unknown"
    user_agent = request.headers.get("user-agent", "unknown")

    claims = _bearer_claims(request)
    if claims.get("sid"):
        session_state.revoke_session(
            claims["sid"], session_state.refresh_lifetime_end(claims.get("iat"))
        )
    response.delete_cookie("refresh_token", path="/", domain=config.get_cookie_domain())

    # Get the SQLAlchemy session
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    with session_local() as session:
        # Get user for audit logging
        user = (
            session.query(models.User)
            .filter(models.User.userid == current_user)
            .first()
        )

        # The recovery account has no row: its sign-out is audited too.
        AuditService.log(
            db=session,
            user_id=user.id if user else None,
            username=current_user,
            action_type=ActionType.LOGOUT,
            entity_type=EntityType.AUTHENTICATION,
            entity_id=str(user.id) if user else None,
            entity_name=current_user,
            description=f"User {current_user} logged out",
            result=Result.SUCCESS,
            ip_address=client_ip,
            user_agent=user_agent,
        )

    return {"message": _("Logout successful")}
