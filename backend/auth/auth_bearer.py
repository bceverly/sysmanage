# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module is used to verify the JWT token we use for authentication
"""

from typing import Optional

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from backend.auth import api_key as api_key_auth
from backend.auth import session_state
from backend.auth.api_key import authenticate_api_key, looks_like_api_key
from backend.auth.auth_handler import decode_jwt
from backend.config import config
from backend.i18n import _, request_language
from backend.startup.audit_trail_middleware import remember_principal

# Marks a 403 as "your credentials are unusable -- log in again", as opposed
# to "you may not do this".  The frontend sends the user to /login ONLY for
# 403s carrying it: it used to match the (translated) detail text, so every
# permission denial worded differently -- "Only an administrator can change
# the threat model" -- logged the user out (production, 2026-10-16).
AUTH_FAILURE_HEADERS = {"WWW-Authenticate": "Bearer"}


class JWTBearer(HTTPBearer):
    """
    This is a subclass of the FastAPI HTTPBearer class that is used to manage
    authentication via JWT
    """

    def __init__(self, auto_error: bool = True):
        """
        We are turning on auto_error here
        """
        super().__init__(auto_error=auto_error)

    async def __call__(self, request: Request):
        """
        This function verifies the JWT token as well as the overall
        credential scheme used.
        """
        credentials: HTTPAuthorizationCredentials = await super().__call__(request)
        if credentials:
            if credentials.scheme != "Bearer":
                raise HTTPException(
                    status_code=403,
                    detail=_("Invalid authentication scheme."),
                    headers=AUTH_FAILURE_HEADERS,
                )
            token = credentials.credentials
            if looks_like_api_key(token):
                principal = await _check_api_key(request, token)
                remember_principal(request, principal.get("user_id"), "api_key")
            else:
                payload = decode_jwt(token)
                live = bool(payload) and session_state.cached_answer(payload)
                if payload and live is None:
                    # A cache miss reads the database: in the thread pool,
                    # never on the event loop.
                    live = await run_in_threadpool(
                        session_state.session_is_live, payload
                    )
                if not live:
                    raise HTTPException(status_code=401, detail=_("Expired token."))
                remember_principal(request, payload.get("user_id"), "session")

            await _remember_language(token)
            return credentials.credentials

        raise HTTPException(
            status_code=403,
            detail=_("Invalid authorization code."),
            headers=AUTH_FAILURE_HEADERS,
        )

    def verify_jwt(self, jwtoken: str) -> bool:
        """
        This function decodes and verifies the JWT token.

        Only an access token of a session still live is accepted
        (``backend.auth.session_state``): a refresh, MFA-pending or download
        token never is, nor a token whose sign-in was signed out or revoked.

        Phase 13.2: when the credential is not a valid JWT, it may be an API
        key (``smk_`` prefix) presented in the same Bearer header -- those are
        validated against the ``api_key`` table so automation can reach every
        JWT-protected endpoint unchanged.  Reads the database: call it off the
        event loop.
        """
        if looks_like_api_key(jwtoken):
            return authenticate_api_key(jwtoken) is not None
        try:
            payload = decode_jwt(jwtoken)
        except (ValueError, TypeError, KeyError):
            payload = None
        return bool(payload) and session_state.session_is_live(payload)


async def _check_api_key(request: Request, token: str) -> dict:
    """Authenticate an API key: 429 after too many wrong keys from one
    address, 401 for an unusable key, 403 when the key's scope does not cover
    the request's method (a read-only key on a write)."""
    from backend.security.client_address import (  # noqa: PLC0415
        request_client_address,
    )

    address = request_client_address(request)
    if api_key_auth.too_many_failures(address):
        raise HTTPException(
            status_code=429,
            detail=_("Too many invalid API keys. Try again later."),
            headers={"Retry-After": str(int(api_key_auth.FAILED_KEY_WINDOW_SECONDS))},
        )
    principal = await run_in_threadpool(authenticate_api_key, token)
    if principal is None:
        api_key_auth.record_failure(address)
        raise HTTPException(status_code=401, detail=_("Expired token."))
    if not api_key_auth.scope_allows(principal.get("scopes"), request.method):
        raise HTTPException(
            status_code=403,
            detail=_("This API key is read-only."),
        )
    return principal


async def _remember_language(token: str) -> None:
    """Store the UI language a signed-in person's request carries, for the
    mail the server sends them later (backend/services/user_language.py).
    Only for a person's session token: an API key is automation, whose
    Accept-Language says nothing about anyone's UI.  Never fails the
    request."""
    if not request_language() or looks_like_api_key(token):
        return
    try:
        from backend.services.user_language import (  # noqa: PLC0415
            remember_request_language,
        )

        payload = decode_jwt(token) or {}
        await remember_request_language(payload.get("user_id"))
    except Exception:  # pylint: disable=broad-except
        return


async def get_current_user(  # NOSONAR
    token: str = Depends(JWTBearer()),
) -> str:
    """
    Extract the current user's userid from the JWT token.
    """
    try:
        payload = decode_jwt(token)
        if payload and "user_id" in payload:
            return payload["user_id"]
    except (ValueError, TypeError, KeyError):
        # Any decode/validation problem falls through to the 401 below;
        # we intentionally swallow the specific exception details rather
        # than echoing them back to the client.
        payload = None  # noqa: F841 -- placates py/empty-except

    # Phase 13.2: fall back to API-key auth when the credential is an API key
    # rather than a JWT, so automation resolves to the owning user's identity.
    if looks_like_api_key(token):
        # A database lookup: in the thread pool, never on the event loop
        # (every API-key request used to wait for a pooled connection there).
        principal = await run_in_threadpool(authenticate_api_key, token)
        if principal and principal.get("user_id"):
            return principal["user_id"]

    raise HTTPException(status_code=401, detail=_("Could not validate credentials"))


def require_authenticated_user(current_user: str = Depends(get_current_user)):
    """Resolve the authenticated ``User`` (with security roles) on the MAIN engine.

    The data-plane authorization layer (Phase 13.1).  User identities and role
    grants are **server-global** -- they live with the registry, not in per-tenant
    databases -- so this dependency always loads the user from ``db.get_engine()``
    regardless of the active tenant.  Data-plane handlers inject this for their
    permission checks and pair it with a tenant-routed data session
    (``get_tenant_db`` / ``request_sessionmaker``), so authz stays central while
    entity data routes per tenant.

    The returned ``User`` is **detached** with its role cache populated, so
    ``user.has_role(...)``, ``user.id`` and ``user.userid`` keep working after the
    session closes -- making this a drop-in for the old in-handler
    ``query(User) -> load_role_cache -> has_role`` pattern.
    """
    from sqlalchemy.orm import sessionmaker  # noqa: PLC0415

    from backend.persistence import db as db_module  # noqa: PLC0415
    from backend.persistence.models import User  # noqa: PLC0415

    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )
    session = session_local()
    try:
        user = session.query(User).filter(User.userid == current_user).first()
        if user is None:
            raise HTTPException(status_code=401, detail=_("User not found."))
        # Populate the role cache while the session is live, then detach so the
        # object is safe to use after the session closes (authz is read-only).
        user.load_role_cache(session)
        session.expunge(user)
        return user
    finally:
        session.close()


async def get_current_tenant(  # NOSONAR
    token: str = Depends(JWTBearer()),
) -> Optional[str]:
    """Resolve and verify the request's active tenant -- Phase 13.1.B.

    Behavior by deployment mode:

    * **Multi-tenancy disabled (default).** Returns ``None`` -- there is no
      tenant scoping and every endpoint behaves exactly as in single-tenant
      mode.  No registry lookup is performed.
    * **Multi-tenancy enabled.** Reads the ``tenant_id`` claim from the
      token.  If absent (e.g. a user with several grants who hasn't picked
      one yet), returns ``None`` and lets the caller decide.  If present,
      it is **verified against the registry**: the user must hold a live,
      non-expired grant to that active tenant, else 403.  This is the
      membership check that makes a stolen/forged ``tenant_id`` claim
      useless on its own.
    """
    if not config.is_multitenancy_enabled():
        return None

    try:
        payload = decode_jwt(token) or {}
    except (ValueError, TypeError, KeyError):
        payload = {}

    # Phase 13.2: API keys carry their tenant pin in the api_key row, not a JWT
    # claim -- resolve the principal the same way when the credential is a key.
    if not payload and looks_like_api_key(token):
        payload = authenticate_api_key(token) or {}

    tenant_id = payload.get("tenant_id")
    if not tenant_id:
        return None

    user_id = payload.get("user_id")

    # Late imports avoid a module-load cycle (partitions → db → config) and
    # keep auth_bearer importable in contexts that never touch the registry.
    from backend.persistence.partitions import (  # noqa: PLC0415
        PARTITION_REGISTRY,
        get_sessionmaker,
    )
    from backend.services import registry_service  # noqa: PLC0415

    session = get_sessionmaker(partition=PARTITION_REGISTRY)()
    try:
        # The claim is the login id (an email); grants name registry_user.id.
        # Map it first, as login and account switching do -- passing the email
        # straight through failed on PostgreSQL's UUID column (HTTP 500 on every
        # request that depends on this, e.g. creating an API key).
        registry_user_id = registry_service.resolve_registry_user_id(session, user_id)
        if registry_user_id is None or not registry_service.has_active_grant(
            session, registry_user_id, tenant_id
        ):
            raise HTTPException(
                status_code=403,
                detail=_("You do not have access to the selected account."),
            )
    finally:
        session.close()

    return tenant_id
