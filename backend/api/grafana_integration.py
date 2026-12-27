# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Grafana integration API endpoints for managing Grafana server connections.
"""

import logging
import os
import ssl
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import joinedload, sessionmaker

from backend.api.error_constants import (
    GRAFANA_API_KEY,
    GRAFANA_API_KEY_LABEL,
    MONITORING_SERVER,
)
from backend.api.host_utils import validate_host_approval_status
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.persistence import db, models
from backend.persistence.partitions import iter_host_databases
from backend.security.roles import SecurityRoles
from backend.services import openbao_health
from backend.services.audit_service import AuditService, EntityType
from backend.services.vault_service import VaultError, VaultService
from backend.utils.bounded_http import BoundedClient, ResponseTooLarge
from backend.utils.output_safety import check_http_url, excerpt
from backend.utils.verbosity_logger import sanitize_log

router = APIRouter()
logger = logging.getLogger(__name__)


def _api_key_from_secret_data(secret_data):
    """Pull the API key out of a vault response, trying each known path."""
    api_key = None
    if not secret_data:
        return api_key
    # Path 1: data.data.content
    api_key = secret_data.get("data", {}).get("data", {}).get("content")
    if not api_key:
        # Path 2: data.content
        api_key = secret_data.get("data", {}).get("content")
    if not api_key:
        # Path 3: content (direct)
        api_key = secret_data.get("content")
    # Trim whitespace from retrieved key
    if api_key:
        api_key = api_key.strip()
        # logs the length only
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.debug(
            "API key found: True, length=%s",
            len(api_key),
        )
    else:
        logger.debug("API key found: False")
    return api_key


def _find_grafana_api_key_secret(session, vault_token):
    """Return the Secret row holding the Grafana API key for ``vault_token``."""
    return (
        session.query(models.Secret)
        .filter(
            models.Secret.name == GRAFANA_API_KEY,
            models.Secret.secret_type
            == GRAFANA_API_KEY_LABEL,  # nosec B105  # type label, not a password
            models.Secret.vault_token == vault_token,
        )
        .first()
    )


def _retrieve_prometheus_api_key(settings, session):
    """Retrieve the Grafana API key for datasource setup, or None (logged)."""
    try:
        vault_service = VaultService()
        secret = _find_grafana_api_key_secret(session, settings.api_key_vault_token)

        if not secret:
            logger.warning("Cannot configure Prometheus: API key secret not found")
            return None

        secret_data = vault_service.retrieve_secret(
            secret.vault_path, settings.api_key_vault_token
        )
        # Don't log secret data structure to avoid potential information disclosure

        # Try different possible paths for the API key
        api_key = _api_key_from_secret_data(secret_data)

        if not api_key:
            logger.warning(
                "Cannot configure Prometheus: Failed to retrieve API key from secret_data"
            )
            return None

    except Exception as e:  # pylint: disable=broad-except
        # logs the vault error, never the key
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.exception("Failed to retrieve API key from vault: %s", e)
        return None
    return api_key


def _find_sysmanage_datasource(client, grafana_url, headers):
    """Return the existing SysManage Prometheus data source, if any."""
    # Check if data source already exists
    datasources_response = client.get(f"{grafana_url}/api/datasources", headers=headers)

    if datasources_response.status_code != 200:
        return None
    datasources = datasources_response.json()
    for ds in datasources:
        if ds.get("type") == "prometheus" and ds.get("name") == "SysManage Prometheus":
            return ds
    return None


def _upsert_prometheus_datasource(
    client, grafana_url, headers, existing_datasource, datasource_config
):
    """Update the existing data source or create a new one."""
    if existing_datasource:
        # Update existing data source
        datasource_config["id"] = existing_datasource["id"]
        datasource_config["uid"] = existing_datasource["uid"]
        response = client.put(
            f"{grafana_url}/api/datasources/{existing_datasource['id']}",
            headers=headers,
            json=datasource_config,
        )
        if response.status_code == 200:
            logger.info("Updated Prometheus data source in Grafana")
        else:
            logger.warning(
                "Failed to update Prometheus data source: %s - %s",
                response.status_code,
                response.text,
            )
        return
    # Create new data source
    response = client.post(
        f"{grafana_url}/api/datasources",
        headers=headers,
        json=datasource_config,
    )
    if response.status_code in (200, 201):
        logger.info("Created Prometheus data source in Grafana")
    else:
        logger.warning(
            "Failed to create Prometheus data source: %s - %s",
            response.status_code,
            response.text,
        )


def configure_prometheus_datasource(  # NOSONAR
    settings: "models.GrafanaIntegrationSettings", session
) -> None:
    """
    Configure Prometheus data source in Grafana.

    Args:
        settings: Grafana integration settings with API key
        session: Database session
    """
    grafana_url = settings.grafana_url
    if not grafana_url:
        logger.warning("Cannot configure Prometheus: Grafana URL not available")
        return

    # Get Prometheus URL from environment
    # Use hostname instead of localhost so external Grafana can reach it
    import socket

    hostname = socket.getfqdn()
    prometheus_url = os.getenv("PROMETHEUS_URL", f"http://{hostname}:9091")  # NOSONAR

    # Retrieve API key from vault
    if not settings.api_key_vault_token:
        logger.warning("Cannot configure Prometheus: No API key available")
        return

    api_key = _retrieve_prometheus_api_key(settings, session)
    if not api_key:
        return

    # Configure Prometheus data source in Grafana
    with BoundedClient(timeout=30.0) as client:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        existing_datasource = _find_sysmanage_datasource(client, grafana_url, headers)

        datasource_config = {
            "name": "SysManage Prometheus",
            "type": "prometheus",
            "url": prometheus_url,
            "access": "proxy",
            "basicAuth": False,
            "isDefault": True,
            "jsonData": {
                "httpMethod": "POST",
                "timeInterval": "15s",
            },
        }

        _upsert_prometheus_datasource(
            client, grafana_url, headers, existing_datasource, datasource_config
        )


_MAX_CA_PEM = 65536


def check_ca_pem(value: Optional[str]) -> Optional[str]:
    """A CA certificate given as PEM, checked (28.4); "" clears it."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return ""
    if len(text) > _MAX_CA_PEM:
        raise ValueError(_("The CA certificate must be PEM."))
    try:
        ssl.create_default_context().load_verify_locations(cadata=text)
    except (ssl.SSLError, ValueError) as exc:
        raise ValueError(_("The CA certificate must be PEM.")) from exc
    return text + "\n"


class GrafanaIntegrationRequest(BaseModel):
    """Request model for Grafana integration settings."""

    enabled: bool
    use_managed_server: bool
    host_id: Optional[str] = None
    manual_url: Optional[str] = None
    api_key: Optional[str] = None
    # 28.4: OTLP from deployed collectors over verified TLS.  None leaves the
    # stored value as it is (an older client that does not send them).
    otlp_tls: Optional[bool] = None
    otlp_ca_pem: Optional[str] = None

    @field_validator("manual_url")
    @classmethod
    def _http_url(cls, value):
        # 28.5: the server fetches this URL; http(s) with a host only.
        return check_http_url(value)

    @field_validator("otlp_ca_pem")
    @classmethod
    def _ca_pem(cls, value):
        return check_ca_pem(value)


class GrafanaServerInfo(BaseModel):
    """Model for Grafana server information."""

    id: str
    fqdn: str
    role: str = MONITORING_SERVER
    package_name: str = "grafana"
    package_version: Optional[str] = None
    is_active: bool = False


class GrafanaHealthStatus(BaseModel):
    """Model for Grafana health check status."""

    healthy: bool
    version: Optional[str] = None
    build_info: Optional[dict] = None
    error: Optional[str] = None


@router.get("/grafana-servers", dependencies=[Depends(JWTBearer())])
def get_grafana_servers():
    """
    Get list of hosts that have the Grafana server role.

    A host bound to a tenant has its row (and HostRole) in that tenant's
    database, so this fans out across the bootstrap DB and every provisioned
    tenant DB and combines the results.  In single-tenant / multi-tenancy-off
    mode ``iter_host_databases`` yields only the bootstrap DB, so this is
    identical to the prior single-query behavior.
    """
    servers = []
    for label, _tenant, session in iter_host_databases():
        try:
            # Single query gets both the Host and its matching HostRole;
            # the previous code re-queried HostRole inside the loop (1+N
            # queries -- flagged in the Phase 6 N+1 audit).
            rows = (
                session.query(models.Host, models.HostRole)
                .join(models.HostRole)
                .filter(
                    models.HostRole.role == MONITORING_SERVER,
                    models.HostRole.package_name == "grafana",
                    models.Host.active == True,
                    models.Host.approval_status == "approved",
                )
                .all()
            )
            servers.extend(
                GrafanaServerInfo(
                    id=str(host.id),
                    fqdn=host.fqdn,
                    package_version=grafana_role.package_version,
                    is_active=grafana_role.is_active,
                )
                for host, grafana_role in rows
            )
        except Exception:  # noqa: BLE001 -- one bad DB must not fail the list
            logger.exception("grafana-servers: query failed on %s; skipping", label)
        finally:
            session.close()

    return {"grafana_servers": servers}


@router.get("/settings", dependencies=[Depends(JWTBearer())])
def get_grafana_integration_settings():  # NOSONAR
    """
    Get current Grafana integration settings.
    """
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    with session_local() as session:

        settings = (
            session.query(models.GrafanaIntegrationSettings)
            .options(joinedload(models.GrafanaIntegrationSettings.host))
            .first()
        )

        if not settings:
            # Return default settings if none exist
            return {
                "enabled": False,
                "use_managed_server": True,
                "host_id": None,
                "manual_url": None,
                "api_key": None,
                "otlp_tls": False,
                "otlp_ca_pem": None,
            }

        return settings.to_dict()


def _require_grafana_admin(session, current_user):
    """Return the requesting user, raising unless they may enable Grafana."""
    auth_user = (
        session.query(models.User).filter(models.User.userid == current_user).first()
    )
    if not auth_user:
        raise HTTPException(status_code=401, detail=_("User not found"))
    if auth_user._role_cache is None:
        auth_user.load_role_cache(session)
    if not auth_user.has_role(SecurityRoles.ENABLE_GRAFANA_INTEGRATION):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: ENABLE_GRAFANA_INTEGRATION role required"),
        )
    return auth_user


def _validate_managed_grafana_host(session, request: GrafanaIntegrationRequest):
    """Validate the selected host when using a managed Grafana server."""
    if not (request.use_managed_server and request.host_id):
        return
    host = session.query(models.Host).filter(models.Host.id == request.host_id).first()
    if not host:
        raise HTTPException(status_code=404, detail=_("Host not found"))
    validate_host_approval_status(host)

    # Verify host has Grafana role
    grafana_role = (
        session.query(models.HostRole)
        .filter(
            models.HostRole.host_id == request.host_id,
            models.HostRole.role == MONITORING_SERVER,
            models.HostRole.package_name == "grafana",
        )
        .first()
    )

    if not grafana_role:
        raise HTTPException(
            status_code=400,
            detail=_("Selected host does not have Grafana server role"),
        )


def _store_grafana_api_key(session, api_key: str, req: Request):
    """Store the Grafana API key in the vault and record its Secret row.

    Returns the vault token for the stored secret.
    """
    try:
        vault_service = VaultService()

        # Store API key in vault (trimmed to remove any leading/trailing whitespace)
        vault_result = vault_service.store_secret(
            secret_name=GRAFANA_API_KEY,  # nosec B106  # name, not a password
            secret_data=api_key.strip(),
            secret_type=GRAFANA_API_KEY_LABEL,  # nosec B106  # type label, not a password
            secret_subtype="grafana",
        )

        vault_token = vault_result["vault_token"]

        # Create database entry for the secret (will show up in secrets screen)
        secret_entry = models.Secret(
            name=GRAFANA_API_KEY,  # nosec B106  # name, not a password
            secret_type=GRAFANA_API_KEY_LABEL,  # nosec B106  # type label, not a password
            secret_subtype="grafana",
            vault_token=vault_token,
            vault_path=vault_result["vault_path"],
            created_by=getattr(req.state, "user", {}).get("username", "system"),
            updated_by=getattr(req.state, "user", {}).get("username", "system"),
        )

        # Remove any existing Grafana API key secret
        existing_secret = (
            session.query(models.Secret)
            .filter(
                models.Secret.name == GRAFANA_API_KEY,
                models.Secret.secret_type
                == GRAFANA_API_KEY_LABEL,  # nosec B105  # type label, not a password
            )
            .first()
        )

        if existing_secret:
            session.delete(existing_secret)

        session.add(secret_entry)

    except VaultError as e:
        # logs the vault error, never the key
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.exception("Failed to store Grafana API key in vault: %s", e)
        down = openbao_health.outage_detail()
        raise HTTPException(
            status_code=503 if down else 500,
            detail=down or _("Failed to securely store API key"),
        ) from e
    return vault_token


def _maybe_configure_prometheus(settings, session):
    """Configure the Prometheus data source when enabled with an API key."""
    # If enabled and we have an API key, configure Prometheus data source
    # logs a bool, never the key
    # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
    logger.info(
        "Checking if should configure Prometheus: enabled=%s, has_api_key=%s",
        sanitize_log(settings.enabled),
        bool(settings.api_key_vault_token),
    )
    if settings.enabled and settings.api_key_vault_token:
        logger.info("Configuring Prometheus data source in Grafana...")
        try:
            configure_prometheus_datasource(settings, session)
            logger.info("Prometheus data source configuration completed")
        except Exception as e:  # pylint: disable=broad-except
            logger.warning("Failed to configure Prometheus data source: %s", e)
            # Don't fail the settings update if data source config fails


@router.post("/settings", dependencies=[Depends(JWTBearer())])
def update_grafana_integration_settings(  # NOSONAR
    request: GrafanaIntegrationRequest,
    req: Request,
    current_user=Depends(get_current_user),
):
    """
    Update Grafana integration settings.
    """
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    with session_local() as session:
        # Check if user has permission to enable Grafana integration
        auth_user = _require_grafana_admin(session, current_user)
        # Validate host if using managed server
        _validate_managed_grafana_host(session, request)

        # Get or create settings
        settings = session.query(models.GrafanaIntegrationSettings).first()

        if not settings:
            settings = models.GrafanaIntegrationSettings()
            session.add(settings)

        # Handle API key storage in vault
        vault_token = None
        # Only update API key if it's provided and not the masked placeholder
        if request.api_key and request.api_key.strip() and request.api_key != "***":
            vault_token = _store_grafana_api_key(session, request.api_key, req)

        # Update settings
        settings.enabled = request.enabled
        settings.use_managed_server = request.use_managed_server
        settings.host_id = request.host_id if request.use_managed_server else None
        settings.manual_url = (
            request.manual_url if not request.use_managed_server else None
        )
        if request.otlp_tls is not None:
            settings.otlp_tls = request.otlp_tls
        if request.otlp_ca_pem is not None:
            settings.otlp_ca_pem = request.otlp_ca_pem or None
        # Only update vault token if a new API key was provided
        if vault_token:
            settings.api_key_vault_token = vault_token

        session.commit()
        session.refresh(settings)

        _maybe_configure_prometheus(settings, session)

        # Log audit entry for Grafana integration settings update
        AuditService.log_update(
            db=session,
            entity_type=EntityType.SETTING,
            entity_name="Grafana Integration Settings",
            user_id=auth_user.id,
            username=current_user,
            entity_id=str(settings.id),
            details={
                "enabled": settings.enabled,
                "use_managed_server": settings.use_managed_server,
                "host_id": str(settings.host_id) if settings.host_id else None,
                "manual_url": settings.manual_url,
                "has_api_key": bool(settings.api_key_vault_token),
                "otlp_tls": bool(settings.otlp_tls),
                "has_otlp_ca": bool(settings.otlp_ca_pem),
            },
        )

        return {
            "result": True,
            "message": _("Grafana integration settings updated successfully"),
        }


def _retrieve_grafana_health_api_key(session, settings):
    """Retrieve the Grafana API key for the health check, or None (logged)."""
    api_key = None
    if not settings.api_key_vault_token:
        return api_key
    try:
        vault_service = VaultService()
        # Find the secret in database to get vault path
        secret = _find_grafana_api_key_secret(session, settings.api_key_vault_token)

        if secret:
            secret_data = vault_service.retrieve_secret(
                secret.vault_path, settings.api_key_vault_token
            )
            if secret_data.get("data", {}).get("data", {}).get("content"):
                api_key = secret_data["data"]["data"]["content"]
    except VaultError as e:
        # logs the vault error, never the key
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.warning("Could not retrieve Grafana API key from vault: %s", e)
    except Exception as e:  # pylint: disable=broad-except
        # logs the error, never the key
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
        logger.warning("Unexpected error retrieving API key: %s", e)
    return api_key


def _fetch_grafana_build_info(client, grafana_url, api_key):
    """Return Grafana's buildInfo dict, or None when it cannot be fetched."""
    version_info = None
    try:
        # If we have an API key, try to get more detailed info
        headers = {}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        # Try to get build info for version details
        build_response = client.get(
            f"{grafana_url}/api/frontend/settings", headers=headers
        )
        if build_response.status_code == 200:
            build_data = build_response.json()
            version_info = build_data.get("buildInfo", {})
    except Exception as e:  # pylint: disable=broad-except
        logger.debug("Could not fetch Grafana version info: %s", e)
    return version_info


def _probe_grafana(session, settings, grafana_url):
    """Query the Grafana health endpoint and build the status."""
    # Retrieve API key from vault if available
    api_key = _retrieve_grafana_health_api_key(session, settings)

    # Try to get Grafana health endpoint
    logger.info("Checking Grafana health at URL: %s/api/health", grafana_url)
    with BoundedClient(timeout=10.0) as client:
        # Try health API first
        health_response = client.get(f"{grafana_url}/api/health")

        if health_response.status_code != 200:
            return GrafanaHealthStatus(
                healthy=False,
                error=f"HTTP {health_response.status_code}: {excerpt(health_response.text)}",
            )

        health_response.json()  # NOSONAR

        # Try to get version info
        version_info = _fetch_grafana_build_info(client, grafana_url, api_key)

        return GrafanaHealthStatus(
            healthy=True,
            version=version_info.get("version") if version_info else None,
            build_info=version_info,
        )


def _probe_grafana_safely(session, settings, grafana_url):
    """Run the Grafana probe, turning connection failures into a status."""
    try:
        return _probe_grafana(session, settings, grafana_url)
    except (
        httpx.ReadTimeout,
        httpx.ConnectTimeout,
        httpx.WriteTimeout,
        httpx.PoolTimeout,
    ) as e:
        logger.exception("Grafana health check timeout for %s: %s", grafana_url, e)
        return GrafanaHealthStatus(
            healthy=False,
            error=_("Connection timeout - Grafana server may be unreachable"),
        )
    except httpx.ConnectError as e:
        logger.exception(
            "Grafana health check connection failed for %s: %s", grafana_url, e
        )
        return GrafanaHealthStatus(
            healthy=False,
            error=_("Connection failed - Grafana server may be down or unreachable"),
        )
    except ResponseTooLarge as e:
        logger.warning("Grafana health check: %s", e)
        return GrafanaHealthStatus(healthy=False, error=str(e))
    except Exception as e:  # pylint: disable=broad-except
        logger.exception("Error checking Grafana health: %s", e)
        return GrafanaHealthStatus(
            healthy=False, error=_("Unexpected error checking Grafana health")
        )


@router.get("/health", dependencies=[Depends(JWTBearer())])
def check_grafana_health():  # NOSONAR
    """
    Check the health status of the configured Grafana server.
    """
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db.get_engine()
    )

    with session_local() as session:

        settings = (
            session.query(models.GrafanaIntegrationSettings)
            .options(joinedload(models.GrafanaIntegrationSettings.host))
            .first()
        )

        if not settings:
            raise HTTPException(
                status_code=400, detail=_("Grafana integration has not been configured")
            )

        if not settings.enabled:
            raise HTTPException(
                status_code=400, detail=_("Grafana integration is not enabled")
            )

        try:
            grafana_url = settings.grafana_url
        except Exception as e:
            logger.exception("Error accessing grafana_url property: %s", e)
            raise HTTPException(
                status_code=500, detail=_("Error retrieving Grafana URL")
            ) from e

        if not grafana_url:
            raise HTTPException(
                status_code=400, detail=_("Grafana URL is not configured")
            )

        return _probe_grafana_safely(session, settings, grafana_url)
