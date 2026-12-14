# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
OpenTelemetry eligibility check endpoints.
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.persistence import models
from backend.persistence.db import get_db
from backend.persistence.partitions import request_sessionmaker
from backend.security.roles import SecurityRoles
from backend.services.observability_support import engine_loaded, otel_refusal
from backend.utils.verbosity_logger import sanitize_log

from .models import OpenTelemetryEligibilityResponse

router = APIRouter()
logger = logging.getLogger(__name__)


def _ineligible_reasons(checks: dict, os_detail: Optional[str]):
    """(first reason code, translated reasons) for the failed checks.

    Order is what an operator should fix first: a platform with no plan or
    a missing engine cannot be fixed on the host at all.
    """
    reasons = []
    codes = []
    if not checks["os_supported"]:
        codes.append("unsupported_platform")
        reasons.append(os_detail or "")
    if not checks["engine_loaded"]:
        codes.append("engine_not_loaded")
        reasons.append(
            _(
                "OpenTelemetry deployment requires the Pro+ "
                "observability_engine to be loaded on the server."
            )
        )
    if checks["opentelemetry_installed"]:
        codes.append("already_installed")
        reasons.append(_("OpenTelemetry is already installed"))
    if not checks["grafana_enabled"]:
        codes.append("grafana_disabled")
        reasons.append(_("Grafana integration is not enabled"))
    if not checks["agent_privileged"]:
        codes.append("not_privileged")
        reasons.append(_("Agent is not running in privileged mode"))
    return (codes[0] if codes else None), reasons


@router.get(
    "/hosts/{host_id}/opentelemetry-eligible",
    dependencies=[Depends(JWTBearer())],
    response_model=OpenTelemetryEligibilityResponse,
)
def check_opentelemetry_eligibility(  # NOSONAR
    host_id: str,
    current_user: str = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Check if a host is eligible for OpenTelemetry deployment.

    Eligibility requirements:
    - User has DEPLOY_OPENTELEMETRY role
    - Grafana integration must be enabled and configured
    - OpenTelemetry must not already be deployed
    - Agent must be running in privileged mode

    Args:
        host_id: The ID of the host to check
        current_user: Current authenticated user
        db: Database session

    Returns:
        OpenTelemetryEligibilityResponse with eligibility details
    """
    try:
        # Check RBAC permissions
        with db.begin_nested():
            user = (
                db.query(models.User).filter(models.User.userid == current_user).first()
            )
            if not user:
                raise HTTPException(status_code=401, detail=_("User not found"))

            if user._role_cache is None:
                user.load_role_cache(db)

            logger.info(
                "User %s has roles: %s",
                sanitize_log(current_user),
                user._role_cache.get_role_names() if user._role_cache else "None",
            )
            logger.info(
                "Checking for DEPLOY_OPENTELEMETRY role: %s",
                user.has_role(SecurityRoles.DEPLOY_OPENTELEMETRY),
            )

            has_permission = user.has_role(SecurityRoles.DEPLOY_OPENTELEMETRY)

            if not has_permission:
                logger.warning(
                    "User %s lacks DEPLOY_OPENTELEMETRY role for eligibility check",
                    sanitize_log(current_user),
                )
                return OpenTelemetryEligibilityResponse(
                    eligible=False,
                    has_permission=False,
                    grafana_enabled=False,
                    opentelemetry_installed=False,
                    agent_privileged=False,
                    error_message=_(
                        "Permission denied: DEPLOY_OPENTELEMETRY role required"
                    ),
                    reason="permission_denied",
                )

        # Host + software inventory are tenant-scoped -- route them to the active
        # tenant's database.  (User RBAC above and Grafana settings below are
        # server-global and stay on the bootstrap session.)
        with request_sessionmaker()() as tenant_session:
            host = (
                tenant_session.query(models.Host)
                .filter(
                    models.Host.id == host_id,
                    models.Host.active.is_(True),
                )
                .first()
            )

            if not host:
                raise HTTPException(
                    status_code=404,
                    detail=_("Host not found or not active"),
                )

            # Check if agent is privileged
            agent_privileged = host.is_agent_privileged or False

            # One answer with the deploy endpoint (ROADMAP 28.16 G8): the
            # engine's own platform list, not a name filter here.
            refusal = otel_refusal(host, tenant_session)
            os_supported = refusal is None
            os_detail = refusal.detail if refusal is not None else None

            # Check if OpenTelemetry is already installed
            # We check the software packages table for opentelemetry-related packages
            opentelemetry_installed = (
                tenant_session.query(models.SoftwarePackage)
                .filter(
                    models.SoftwarePackage.host_id == host_id,
                    models.SoftwarePackage.package_name.ilike("%otel%")
                    | models.SoftwarePackage.package_name.ilike("%opentelemetry%")
                    | models.SoftwarePackage.package_name.ilike("%alloy%"),
                )
                .first()
            ) is not None

        # Check Grafana integration settings (server-global singleton).
        grafana_settings = (
            db.query(models.GrafanaIntegrationSettings).filter_by(enabled=True).first()
        )

        grafana_enabled = grafana_settings is not None
        checks = {
            "os_supported": os_supported,
            "engine_loaded": engine_loaded(),
            "opentelemetry_installed": opentelemetry_installed,
            "grafana_enabled": grafana_enabled,
            "agent_privileged": agent_privileged,
        }
        reason, reasons = _ineligible_reasons(checks, os_detail)
        eligible = reason is None

        logger.info(
            "OpenTelemetry eligibility for host %s: grafana_enabled=%s, opentelemetry_installed=%s, agent_privileged=%s, eligible=%s",
            sanitize_log(host_id),
            grafana_enabled,
            opentelemetry_installed,
            agent_privileged,
            eligible,
        )

        error_message = "; ".join(reasons) if reasons else None

        return OpenTelemetryEligibilityResponse(
            eligible=eligible,
            has_permission=True,  # User has DEPLOY_OPENTELEMETRY role if we got here
            grafana_enabled=grafana_enabled,
            opentelemetry_installed=opentelemetry_installed,
            agent_privileged=agent_privileged,
            error_message=error_message,
            reason=reason,
            os_supported=os_supported,
            engine_loaded=checks["engine_loaded"],
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error checking OpenTelemetry eligibility: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to check OpenTelemetry eligibility: %s") % str(e),
        ) from e
