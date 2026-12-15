# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module manages the JWT aut mechanism used by the backend.
"""

import secrets
import time
from typing import Optional

import jwt
import jwt.exceptions

from backend.config import config

# Read the YAML file
the_config = config.get_config()

# jwt_secret is a B-bucket secret (Phase 13.1.H): in OpenBAO-backed v3.0
# deployments it is absent from the minimal YAML and overlaid at startup by
# secrets_bootstrap.refresh_secrets_from_openbao(), which reassigns this
# global.  Read it defensively so module import never crashes before that
# overlay runs (it also lets the test harness patch the global).  The empty
# default matches the fallback used by config._config_secret.
JWT_SECRET = the_config.get("security", {}).get("jwt_secret", "")
JWT_ALGORITHM = the_config.get("security", {}).get("jwt_algorithm", "HS256")


def token_response(token: str):
    """
    This is a helper function to create a JSON payload from a jwt token
    """
    # Returning authentication token
    return {"Authorization": token}


def sign_jwt(user_id: str, tenant_id: Optional[str] = None):
    """
    This function signs/encodes a JWT token.

    Phase 13.1.B: when ``tenant_id`` is provided the token carries the
    user's **active tenant** (the basis for tenant routing + account
    switching).  When it is ``None`` -- the single-tenant default and every
    pre-13.1 caller -- no ``tenant_id`` claim is added and the token shape
    is byte-for-byte identical to before, so existing behavior is
    unchanged.
    """
    # Create the payload
    payload = {
        "user_id": user_id,
        # Phase 13.1.H: resolve the timeout at call time (DB setting → YAML),
        # so a Settings-UI change takes effect without a server restart.
        "expires": time.time() + config.get_jwt_auth_timeout(),
    }
    if tenant_id is not None:
        payload["tenant_id"] = str(tenant_id)

    # Encode the token
    the_token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

    return the_token


def sign_refresh_token(user_id: str, tenant_id: Optional[str] = None):
    """
    This function signs/encodes a JWT refresh token.

    Carries the active ``tenant_id`` (when supplied) so a refresh preserves
    the user's selected tenant; omitted entirely in single-tenant mode.
    """
    # Create the payload
    payload = {
        "user_id": user_id,
        "expires": time.time() + config.get_jwt_refresh_timeout(),
    }
    if tenant_id is not None:
        payload["tenant_id"] = str(tenant_id)

    # Encode the token
    the_token = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

    return the_token


# MFA-pending tokens are short-lived (5 min default) so a stolen pending
# token can't be sat on indefinitely.  They carry a ``mfa_pending: True``
# claim that the JWTBearer dependency rejects -- only the dedicated
# ``/api/auth/mfa/verify`` endpoint accepts them.
_MFA_PENDING_TTL_SECONDS = 5 * 60


def sign_mfa_pending_token(user_id: str) -> str:
    """Sign a short-lived token that authorises ``/api/auth/mfa/verify``
    only -- i.e. proof that the password check just succeeded but the
    second factor still has to clear.

    The random ``jti`` identifies this one challenge, so the verify
    endpoint can cap the guesses made with it and refuse it once it has
    succeeded (``backend.security.mfa_pending_guard``)."""
    payload = {
        "user_id": user_id,
        "expires": time.time() + _MFA_PENDING_TTL_SECONDS,
        "mfa_pending": True,
        "jti": secrets.token_urlsafe(16),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_mfa_pending_token(token: str):
    """Decode an MFA-pending token, returning its payload only when the
    ``mfa_pending`` claim is set and the token hasn't expired.  Used by
    the verify endpoint to re-authorize the second-factor exchange.
    """
    try:
        decoded = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except (jwt.exceptions.InvalidTokenError, jwt.exceptions.DecodeError):
        return None
    if decoded.get("expires", 0) < time.time():
        return None
    if not decoded.get("mfa_pending"):
        return None
    return decoded


# Air-gap ISO download tokens are short-lived, single-purpose tokens that
# authorize ONE streaming ISO download.  A browser can't put the session
# JWT in the Authorization header when it follows a plain download link,
# and buffering a multi-GB ISO through fetch() to add the header OOMs the
# tab -- so the UI requests one of these (authenticated) and then navigates
# the browser straight to the token-authed download route.  Scoped to a
# single run_id and expiring in minutes so a leaked URL is low-impact.
_AIRGAP_DOWNLOAD_TTL_SECONDS = 5 * 60


def sign_airgap_download_token(run_id: str) -> str:
    """Sign a short-lived token authorizing a streaming download of one
    air-gap collection run's ISO (and nothing else)."""
    payload = {
        "run_id": str(run_id),
        "scope": "airgap-iso-download",
        "expires": time.time() + _AIRGAP_DOWNLOAD_TTL_SECONDS,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_airgap_download_token(token: str, run_id: str) -> bool:
    """Return True only when ``token`` is a valid, unexpired air-gap
    download token scoped to ``run_id``."""
    try:
        decoded = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except (jwt.exceptions.InvalidTokenError, jwt.exceptions.DecodeError):
        return False
    return (
        decoded.get("scope") == "airgap-iso-download"
        and str(decoded.get("run_id")) == str(run_id)
        and decoded.get("expires", 0) >= time.time()
    )


def sign_airgap_bundle_token(bundle_id: str) -> str:
    """Sign a short-lived token authorizing a streaming download of one
    air-gap bundle ISO (and nothing else).  Same rationale as
    ``sign_airgap_download_token`` -- a browser following a plain
    download link can't set the Authorization header, and buffering a
    multi-GB bundle through fetch() to add it OOMs the tab."""
    payload = {
        "bundle_id": str(bundle_id),
        "scope": "airgap-bundle-download",
        "expires": time.time() + _AIRGAP_DOWNLOAD_TTL_SECONDS,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_airgap_bundle_token(token: str, bundle_id: str) -> bool:
    """Return True only when ``token`` is a valid, unexpired air-gap
    bundle-download token scoped to ``bundle_id``."""
    try:
        decoded = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except (jwt.exceptions.InvalidTokenError, jwt.exceptions.DecodeError):
        return False
    return (
        decoded.get("scope") == "airgap-bundle-download"
        and str(decoded.get("bundle_id")) == str(bundle_id)
        and decoded.get("expires", 0) >= time.time()
    )


def decode_jwt(token: str) -> Optional[dict]:
    """
    This function decodes a JWT token
    """
    try:
        decoded_token = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])

        # Test to see if the token has expired
        if decoded_token["expires"] >= time.time():
            return decoded_token

        # Token has expired
        return None
    except (jwt.exceptions.InvalidTokenError, jwt.exceptions.DecodeError):
        # JWT decoding exception
        return {}
    except (ValueError, TypeError, KeyError):
        # Uncaught exception in JWT decoding
        return None
