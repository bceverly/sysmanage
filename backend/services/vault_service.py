# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Service for interacting with OpenBAO vault to store and retrieve secrets.
"""

import json
import logging
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from backend.config import config
from backend.i18n import _

logger = logging.getLogger(__name__)

# Constants for vault paths
VAULT_DATA_PATH = "/data/"


class VaultError(Exception):
    """Exception raised for vault-related errors.

    ``transient`` marks errors worth retrying through a brief outage -- a 5xx
    from OpenBAO (e.g. its database secrets engine could not reach the
    PostgreSQL primary mid-failover) or a connection/timeout to OpenBAO itself.
    Permanent errors (403 permission denied, 4xx client errors, engine not
    mounted, no token) are ``transient=False`` and must NOT be retried.
    ``status_code`` is the HTTP status when the error came from a response.
    """

    def __init__(self, message, *, status_code=None, transient=False):
        super().__init__(message)
        self.status_code = status_code
        self.transient = transient


SECRET_REFERENCE_PREFIX = "ref-"


def new_secret_reference() -> str:
    """A unique, non-secret handle for a stored secret's row (ROADMAP 28.5)."""
    return f"{SECRET_REFERENCE_PREFIX}{uuid.uuid4().hex}"


# The token role support-grant leases are minted through; written by
# scripts/openbao_init_unseal.py and scripts/provision_bootstrap.py.
SUPPORT_LEASE_ROLE = "sysmanage-support-lease"


def run_with_vault_retry(
    func, *args, max_attempts=None, base_delay=None, max_delay=None, **kwargs
):
    """Bounded retry around an OpenBAO call, retrying only transient VaultErrors.

    Covers the PostgreSQL-failover promotion gap (Phase 15.1) where OpenBAO's
    database secrets engine can't reach the primary to mint a credential and
    returns 5xx (or OpenBAO itself is briefly unreachable). A permanent
    VaultError (permission denied, 4xx, engine not mounted) is re-raised on the
    first occurrence.

    NOTE: minting a credential is not perfectly idempotent -- if OpenBAO created
    the role but the response was lost (timeout), a retry mints a second,
    short-lived lease. This is bounded: the orphan lease auto-expires at its
    TTL. Lease lookups/renews are fully idempotent.
    """
    from backend.persistence.db_retry import (  # noqa: PLC0415
        DEFAULT_BASE_DELAY,
        DEFAULT_MAX_ATTEMPTS,
        DEFAULT_MAX_DELAY,
    )

    max_attempts = DEFAULT_MAX_ATTEMPTS if max_attempts is None else max_attempts
    base_delay = DEFAULT_BASE_DELAY if base_delay is None else base_delay
    max_delay = DEFAULT_MAX_DELAY if max_delay is None else max_delay

    attempt = 0
    while True:
        try:
            return func(*args, **kwargs)
        except VaultError as exc:
            if not getattr(exc, "transient", False):
                raise
            attempt += 1
            if attempt >= max_attempts:
                logger.exception(
                    "OpenBAO call failed after %d attempt(s) (transient, likely "
                    "failover window not yet closed)",
                    attempt,
                )
                raise
            delay = min(base_delay * (2 ** (attempt - 1)), max_delay)
            logger.warning(
                "Transient OpenBAO error (attempt %d/%d) -- retrying in %.1fs: %s",
                attempt,
                max_attempts,
                delay,
                exc,
            )
            time.sleep(delay)


# Vault subpath layout per secret type: (base path, allowed subtypes,
# default subpath used when the subtype is not one of the allowed ones).
_SECRET_PATH_RULES = {
    # SSH keys: ssh/public, ssh/private, ssh/ca
    "ssh_key": ("ssh", ["public", "private", "ca"], "private"),
    # SSL certificates: pki/root, pki/intermediate, pki/chain, pki/key_file, pki/certificate
    "ssl_certificate": (
        "pki",
        ["root", "intermediate", "chain", "key_file", "certificate"],
        "certificate",
    ),
    # Database credentials: db/postgresql, db/mysql, db/oracle, db/sqlserver, db/sqlite
    "database_credentials": (
        "db",
        ["postgresql", "mysql", "oracle", "sqlserver", "sqlite"],
        "postgresql",
    ),
    # API keys: api/github, api/salesforce
    "api_keys": ("api", ["github", "salesforce"], "github"),
    # API Keys: api/grafana, api/github, api/salesforce
    "API Key": ("api", ["grafana", "github", "salesforce"], "default"),
}


def _secret_base_and_subpath(secret_type: str, secret_subtype: Optional[str]):
    """Return the (base_path, subpath) a secret of this type is stored under."""
    rule = _SECRET_PATH_RULES.get(secret_type)
    if rule is None:
        # Fallback for unknown types
        return secret_type, secret_subtype or "default"
    base_path, allowed, default_subpath = rule
    if secret_subtype in allowed:
        return base_path, secret_subtype
    return base_path, default_subpath  # Default fallback


def _raise_for_vault_status(response) -> None:
    """Raise VaultError for a 403 or any other 4xx/5xx vault response."""
    if response.status_code == 403:
        raise VaultError(
            _("Permission denied"),
            status_code=403,
            transient=False,
        )
    if response.status_code >= 400:
        error_msg = response.text or f"HTTP {response.status_code}"
        # 5xx = OpenBAO reached but its backend op failed (e.g. its DB
        # secrets engine could not reach the primary mid-failover) ->
        # transient. 4xx = a client error that won't fix on retry.
        raise VaultError(
            f"Vault API error: {error_msg}",
            status_code=response.status_code,
            transient=response.status_code >= 500,
        )


class VaultService:
    """Service for managing secrets in OpenBAO vault."""

    def __init__(self):
        self.vault_config = config.get_vault_config()
        self.base_url = self.vault_config.get("url", "http://localhost:8200")
        self.token = self.vault_config.get("token", "") or self._load_token_file()
        self.mount_path = self.vault_config.get("mount_path", "secret")
        self.timeout = self.vault_config.get("timeout", 30)
        # True by default; a CA bundle path also works (requests takes one),
        # which is the right answer for OpenBAO behind a private CA.  False is
        # an explicit operator choice and is called out, never a default (28.4).
        self.verify_ssl = self.vault_config.get("verify_ssl", True)
        if self.verify_ssl is False and str(self.base_url).startswith("https://"):
            logger.warning(
                "vault.verify_ssl is false: the OpenBAO certificate at %s is not "
                "checked, so the vault token is unprotected in transit. Set "
                "vault.verify_ssl to the CA bundle path instead.",
                self.base_url,
            )

        # Configure session with retries
        self.session = requests.Session()
        retry_strategy = Retry(
            total=3,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self.session.mount("http://", adapter)  # NOSONAR
        self.session.mount("https://", adapter)

        # Set default headers
        self.session.headers.update(
            {"X-Vault-Token": self.token, "Content-Type": "application/json"}
        )

    @staticmethod
    def _load_token_file() -> str:
        """Read the app's OpenBAO token from disk when not set in config.

        Phase 13.1.H bootstrap: ``sysmanage.yaml`` no longer carries the vault
        token.  The OpenBAO init/unseal one-shot writes an app-readable token
        file (default ``/etc/sysmanage/openbao-token``, root's, readable by
        the service's group, 0640); we read it here so the data plane can authenticate to the
        local OpenBAO without a secret in YAML.  Best-effort: returns "" if the
        file is absent/unreadable, and the existing YAML ``vault.token`` (if
        any) still wins.
        """
        token_file = config.get_vault_config().get(
            "token_file", "/etc/sysmanage/openbao-token"
        )
        try:
            with open(token_file, "r", encoding="utf-8") as handle:
                return handle.read().strip()
        except OSError:
            return ""

    def make_raw_request(
        self, method: str, path: str, data: Optional[Dict] = None
    ) -> Dict[str, Any]:
        """Public wrapper over the raw vault API call (Phase 13.1.C).

        Used by the database-secrets broker to hit engine/lease endpoints
        (e.g. ``database/creds/<role>``, ``sys/leases/renew``) that aren't
        modeled by the KV-oriented helpers.
        """
        return self._make_request(method, path, data)

    def create_support_lease(
        self, *, ttl_seconds: int, metadata: Optional[Dict[str, str]] = None
    ) -> Optional[str]:
        """Mint a short-lived OpenBAO token whose lease mirrors a support grant.

        Phase 13.1.E: binds a vendor-support / break-glass grant to a live
        OpenBAO lease object.  The token is created with ``ttl`` /
        ``explicit_max_ttl`` equal to the grant window and is **orphaned**
        (``no_parent``) and **non-renewable**, so it auto-expires exactly when
        the grant does and can never outlive it.  It is not used to authenticate
        anything -- it exists as a vault-visible, individually-revocable lease
        bound to the grant.  ``metadata`` (user/tenant/role/reason) is attached
        so an operator can identify the lease via ``token lookup-accessor``.

        Returns the token's **accessor** (the revocation handle), or ``None``
        when vault is disabled/unreachable or token creation is not permitted --
        the grant's own ``expires_at`` still enforces the window in that case.
        """
        if not self.vault_config.get("enabled", False):
            return None
        try:
            ttl = max(1, int(ttl_seconds))
            payload: Dict[str, Any] = {
                "ttl": f"{ttl}s",
                "explicit_max_ttl": f"{ttl}s",
                "num_uses": 0,
                "renewable": False,
                "no_parent": True,
                "display_name": "sysmanage-support-grant",
            }
            if metadata:
                payload["meta"] = {k: str(v) for k, v in metadata.items()}
            try:
                # The least-privilege app token mints through its own token
                # role (orphan, non-renewable, default policy only): it holds
                # no sudo on auth/token/create (ROADMAP 28.5).
                resp = self._make_request(
                    "POST", f"auth/token/create/{SUPPORT_LEASE_ROLE}", payload
                )
            except VaultError:
                # An OpenBAO not yet set up by this release has no such
                # role; a root token can still create the lease directly.
                resp = self._make_request("POST", "auth/token/create", payload)
            return (resp or {}).get("auth", {}).get("accessor") or None
        except VaultError as exc:
            logger.warning("Could not mint support-grant lease: %s", exc)
            return None

    def renew_own_token(self) -> bool:
        """Renew the server's own (periodic) token; best-effort.  A token
        that never expires (a root token) is left alone."""
        if not self.vault_config.get("enabled", False) or not self.token:
            return False
        try:
            own = (self._make_request("GET", "auth/token/lookup-self") or {}).get(
                "data"
            ) or {}
            if "root" in (own.get("policies") or []):
                # Says so twice a day: a token in sysmanage.yaml (vault.token)
                # wins over the token file, so an upgrade cannot replace it
                # (28.5 lab proof, 2026-12-18).
                logger.warning(
                    "The server is using OpenBAO's ROOT token, which can read "
                    "and change everything in OpenBAO.  Remove vault.token from "
                    "sysmanage.yaml so the server reads the least-privilege "
                    "token file, and do not run the OpenBAO init unit with "
                    "--root-app-token."
                )
            if not own.get("ttl"):
                return True  # never expires (a root token): nothing to renew
            self._make_request("POST", "auth/token/renew-self", {})
            return True
        except VaultError as exc:
            logger.warning("Renewing the server's own OpenBAO login failed: %s", exc)
            return False

    def revoke_support_lease(self, accessor: str) -> bool:
        """Revoke a support-grant lease by its token accessor (Phase 13.1.E).

        Best-effort: returns ``True`` on success, ``False`` when vault is
        disabled/unreachable or the accessor is empty/already gone.  Idempotent --
        revoking an already-expired/absent accessor is treated as success.
        """
        if not accessor or not self.vault_config.get("enabled", False):
            return False
        try:
            self._make_request(
                "POST", "auth/token/revoke-accessor", {"accessor": accessor}
            )
            return True
        except VaultError as exc:
            logger.warning("Could not revoke support-grant lease: %s", exc)
            return False

    def _send_request(self, method: str, url: str, data: Optional[Dict]):
        """Send one HTTP request to the vault with the configured session."""
        if method.upper() == "GET":
            return self.session.get(url, timeout=self.timeout, verify=self.verify_ssl)
        if method.upper() == "POST":
            return self.session.post(
                url, json=data, timeout=self.timeout, verify=self.verify_ssl
            )
        if method.upper() == "PUT":
            return self.session.put(
                url, json=data, timeout=self.timeout, verify=self.verify_ssl
            )
        if method.upper() == "DELETE":
            return self.session.delete(
                url, timeout=self.timeout, verify=self.verify_ssl
            )
        raise VaultError(f"Unsupported HTTP method: {method}")

    def _make_request(  # NOSONAR
        self, method: str, path: str, data: Optional[Dict] = None
    ) -> Dict[str, Any]:
        """Make a request to the vault API with error handling."""
        if not self.vault_config.get("enabled", False):
            raise VaultError(_("Vault is not enabled"))

        if not self.token:
            raise VaultError(_("Vault token not configured"))

        # SSRF / path-traversal barrier.  ``path`` is a caller-supplied vault API
        # path that may embed user-influenced data (secret ids, key names), so it
        # must stay a plain relative path under the FIXED vault base URL.
        # Allowlist the characters real vault paths use and reject traversal --
        # otherwise a crafted path could reach an unintended endpoint (e.g.
        # ``sys/seal``) or inject a scheme/host/credentials into the request URL.
        if ".." in path or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", path):
            raise VaultError(_("Invalid vault path"))

        url = f"{self.base_url}/v1/{path}"

        try:
            response = self._send_request(method, url, data)

            # Check for HTTP errors
            if response.status_code == 404:
                return {}  # Not found is often expected in vault operations
            _raise_for_vault_status(response)

            # Parse JSON response
            if response.content:
                return response.json()
            return {}

        except requests.exceptions.ConnectionError as exc:
            raise VaultError(
                _("Cannot connect to vault server"),
                transient=True,
            ) from exc
        except requests.exceptions.Timeout as exc:
            raise VaultError(_("Vault request timed out"), transient=True) from exc
        except requests.exceptions.RequestException as e:
            raise VaultError(f"Vault request failed: {str(e)}", transient=True) from e
        except json.JSONDecodeError as exc:
            raise VaultError(_("Invalid response from vault")) from exc

    def store_secret(  # NOSONAR
        self,
        secret_name: str,
        secret_data: str,
        secret_type: str,
        secret_subtype: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Store a secret in the vault and return metadata for database storage.

        Args:
            secret_name: Name of the secret
            secret_data: The actual secret content
            secret_type: Type of secret (e.g., 'ssh_key')
            secret_subtype: For SSH keys: 'public' or 'private'

        Returns:
            Dictionary with vault_path and vault_token for database storage
        """
        # Generate unique path for this secret with proper subpath structure
        secret_id = str(uuid.uuid4())

        # Create subpath based on secret type and visibility
        base_path, subpath = _secret_base_and_subpath(secret_type, secret_subtype)

        vault_path = f"{self.mount_path}/data/secrets/{base_path}/{subpath}/{secret_id}"

        # Prepare secret data for vault storage
        vault_data = {
            "data": {
                "name": secret_name,
                "secret_type": secret_type,
                "content": secret_data,
                "secret_subtype": secret_subtype,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        }

        try:
            # Store the secret in vault
            response = self._make_request("PUT", vault_path, vault_data)

            # For KV v2, vault returns version info
            version = None
            if response and "data" in response:
                version = response["data"].get("version")

            return {
                "vault_path": vault_path,
                # A per-secret reference, never a credential: this used to be
                # the server's own OpenBAO token (the ROOT token on most
                # installs), copied into every secrets row (ROADMAP 28.5).
                # The key keeps its old name for the callers that store it.
                "vault_token": new_secret_reference(),
                "version": version,
            }

        except VaultError:
            raise
        except Exception as e:
            raise VaultError(f"Failed to store secret: {str(e)}") from e

    def retrieve_secret(
        self, vault_path: str, vault_token: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Retrieve a secret from the vault.

        Args:
            vault_path: Path where the secret is stored
            vault_token: Token to access the secret (optional, uses default if not provided)

        Returns:
            Dictionary containing the secret data
        """
        # ``vault_token`` is the row's stored reference, never used as a
        # credential: every secret is read with the server's own token
        # (ROADMAP 28.5).  Old rows held a copy of the server's token, which
        # must not keep working after that token is replaced.
        del vault_token

        try:
            response = self._make_request("GET", vault_path)

            if not response or "data" not in response:
                raise VaultError(_("Secret not found"))

            # Extract secret data (KV v2 format)
            secret_data = response["data"].get("data", {})
            if not secret_data:
                raise VaultError(_("Invalid secret format"))

            return secret_data

        except VaultError:
            raise
        except Exception as e:
            raise VaultError(f"Failed to retrieve secret: {str(e)}") from e

    def delete_secret(self, vault_path: str, vault_token: Optional[str] = None) -> bool:
        """
        Delete a secret from the vault.

        Args:
            vault_path: Path where the secret is stored
            vault_token: Token to access the secret (optional)

        Returns:
            True if deletion was successful
        """
        # ``vault_token`` is the row's stored reference, never used as a
        # credential: every secret is read with the server's own token
        # (ROADMAP 28.5).  Old rows held a copy of the server's token, which
        # must not keep working after that token is replaced.
        del vault_token

        try:
            # codeql[py/clear-text-logging-sensitive-data] an OpenBAO path (where a secret lives), never its value
            logger.info("Starting vault deletion for path: %s", vault_path)
            # For KV v2, we need to permanently delete (destroy) the secret
            # First, get the current version number
            try:
                response = self._make_request("GET", vault_path)
                current_version = 1  # Default to 1
                if response and "data" in response and "metadata" in response["data"]:
                    current_version = response["data"]["metadata"].get("version", 1)
                elif not response or not response.get("data"):
                    # Secret doesn't exist in vault - consider it already deleted
                    return True
            except Exception:
                current_version = 1  # Fallback to version 1

            # One DELETE on the metadata path removes every version and the
            # key itself, and it is what the server's least-privilege policy
            # grants (``<mount>/metadata/*`` delete; openbao_init_unseal.py
            # app_policy).  The old order -- soft delete, destroy, then
            # metadata -- needed ``<mount>/delete/*`` and ``<mount>/destroy/*``,
            # which that policy does not hold: every delete failed with
            # "Permission denied" and the value stayed in OpenBAO (found in
            # the 28.5 lab proof, 2026-12-22).  The destroy route stays as the
            # fallback for a token that may destroy but not delete metadata.
            metadata_path = vault_path.replace(VAULT_DATA_PATH, "/metadata/")
            # codeql[py/clear-text-logging-sensitive-data] an OpenBAO path, never the secret's value
            logger.info("Deleting every version at path: %s", metadata_path)
            try:
                self._make_request("DELETE", metadata_path)
                logger.info("Metadata delete successful")
                return True
            except Exception as e:  # pylint: disable=broad-exception-caught
                logger.info(
                    "Metadata delete failed for path %s (%s); destroying the "
                    "version instead",
                    # codeql[py/clear-text-logging-sensitive-data] an OpenBAO path and the request error, never the secret's value
                    metadata_path,
                    str(e),
                )
            self._destroy_version(vault_path, current_version)
            return True

        except VaultError:
            raise
        except Exception as e:
            raise VaultError(f"Failed to delete secret: {str(e)}") from e

    def _destroy_version(self, vault_path: str, current_version: int) -> None:
        """Soft delete, then destroy, ``current_version`` (the fallback of
        delete_secret).  Raises VaultError when the destroy fails, unless
        OpenBAO says the version is already gone."""
        delete_path = vault_path.replace(VAULT_DATA_PATH, "/delete/")
        try:
            self._make_request("DELETE", delete_path)
        except Exception as e:  # pylint: disable=broad-exception-caught
            # The destroy below removes the data either way.
            logger.warning(
                "Soft delete failed for path %s: %s",
                # codeql[py/clear-text-logging-sensitive-data] an OpenBAO path and the request error, never the secret's value
                delete_path,
                str(e),
            )
        destroy_path = vault_path.replace(VAULT_DATA_PATH, "/destroy/")
        try:
            self._make_request("PUT", destroy_path, {"versions": [current_version]})
            logger.info("Destroy successful")
        except Exception as e:
            if "not found" in str(e).lower():
                logger.info("Secret not found during destroy - considering deleted")
                return
            logger.exception("Destroy failed: %s", str(e))
            raise

    def test_connection(self) -> Dict[str, Any]:
        """Test the connection to vault and return status information."""
        try:
            response = self._make_request("GET", "sys/health")
            return {"status": "connected", "vault_info": response}
        except Exception:  # pylint: disable=broad-exception-caught
            # The reason (OpenBAO's answer, a socket error) goes to the log;
            # the caller gets a fixed, translated message.
            logger.exception("Vault connection test failed")
            return {
                "status": "error",
                "error": _(
                    "Could not reach the secrets store. The server log has the details."
                ),
            }


TOKEN_RENEWAL_SECONDS = 12 * 3600


def renew_server_token() -> bool:
    """One renewal pass (the server's own token is periodic, ROADMAP 28.5)."""
    return VaultService().renew_own_token()


async def token_renewal_service(interval_seconds: int = TOKEN_RENEWAL_SECONDS) -> None:
    """Background service: renew the server's OpenBAO token twice a day, so a
    server that runs for longer than the token's period keeps its access.
    Leader only (start it with ``singleton_task``)."""
    from backend.startup.tick_runner import run_periodic  # noqa: PLC0415

    await run_periodic(
        "OpenBAO token renewal",
        renew_server_token,
        interval_seconds,
        600,
        logger=logger,
    )
