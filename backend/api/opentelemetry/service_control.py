# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
OpenTelemetry service control endpoints (start/stop/restart).
"""

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from backend.api.error_constants import (
    error_host_not_found_or_not_active,
    error_user_not_found,
)
from backend.api.host_utils import validate_host_approval_status
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import N_, _
from backend.persistence import models
from backend.persistence.db import get_db
from backend.persistence.partitions import request_sessionmaker
from backend.security.roles import SecurityRoles
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.services.observability_shim import try_engine_otel_service_control
from backend.services.observability_support import raise_if_otel_unsupported
from backend.utils.verbosity_logger import sanitize_log

from .models import OpenTelemetryDeployResponse

router = APIRouter()
logger = logging.getLogger(__name__)


# All three service-control endpoints (start/stop/restart) return
# the same "engine required" detail when the Pro+ engine path
# isn't available.  Hoisted to a module constant so we only have
# one source-of-truth string to update if the wording ever changes.
_ENGINE_REQUIRED_DETAIL = N_(
    "OpenTelemetry service control requires the Pro+ "
    "observability_engine to be loaded on the server."
)


@router.post(
    "/hosts/{host_id}/opentelemetry/start",
    dependencies=[Depends(JWTBearer())],
    response_model=OpenTelemetryDeployResponse,
)
def start_opentelemetry(
    host_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """
    Start OpenTelemetry service on a host.

    Args:
        host_id: The ID of the host
        db: Database session
        current_user: Current authenticated user

    Returns:
        OpenTelemetryDeployResponse indicating success or failure
    """
    try:
        # Check user permissions
        auth_user = (
            db.query(models.User).filter(models.User.userid == current_user).first()
        )
        if not auth_user:
            raise HTTPException(status_code=401, detail=error_user_not_found())

        if auth_user._role_cache is None:
            auth_user.load_role_cache(db)

        if not auth_user.has_role(SecurityRoles.START_OPENTELEMETRY_SERVICE):
            raise HTTPException(
                status_code=403,
                detail=_(
                    "Permission denied: START_OPENTELEMETRY_SERVICE role required"
                ),
            )

        # Host data + the engine platform probe (SoftwarePackage) are
        # tenant-scoped; User RBAC (above) and the audit trail (below) are
        # server-global and stay on the bootstrap ``db`` session.
        with request_sessionmaker()() as tenant_session:
            # Validate host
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
                    detail=error_host_not_found_or_not_active(),
                )

            validate_host_approval_status(host)

            # Capture host scalars for audit/logging after the session closes.
            host_fqdn = host.fqdn

            # Engine path only (Phase 10.2 step 7 close-out, 2026-05-14).
            # The legacy ``start_opentelemetry_service`` WS path was
            # removed alongside the agent's ``opentelemetry_operations.py``.
            # A platform with no plan gets its reason (409), not the 503 (28.16 G8).
            raise_if_otel_unsupported(host, tenant_session)
            engine_msg_id = try_engine_otel_service_control(
                host, "start", tenant_session
            )
            if engine_msg_id is None:
                raise HTTPException(status_code=503, detail=_(_ENGINE_REQUIRED_DETAIL))

        AuditService.log(
            db=db,
            user_id=auth_user.id,
            username=current_user,
            action_type=ActionType.EXECUTE,
            entity_type=EntityType.HOST,
            entity_id=host_id,
            entity_name=host_fqdn,
            description=f"Requested OpenTelemetry start for host {host_fqdn}",
            result=Result.SUCCESS,
            details={"dispatch_path": "engine_plan", "service_action": "start"},
        )
        db.commit()

        logger.info(
            "Queued OpenTelemetry start for host %s (FQDN: %s) via engine_plan",
            sanitize_log(host_id),
            host_fqdn,
        )

        return OpenTelemetryDeployResponse(
            success=True,
            message=_("OpenTelemetry start command queued successfully"),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error starting OpenTelemetry: %s", e)
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=_("Failed to start OpenTelemetry: %s") % str(e),
        ) from e


@router.post(
    "/hosts/{host_id}/opentelemetry/stop",
    dependencies=[Depends(JWTBearer())],
    response_model=OpenTelemetryDeployResponse,
)
def stop_opentelemetry(
    host_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """
    Stop OpenTelemetry service on a host.

    Args:
        host_id: The ID of the host
        db: Database session
        current_user: Current authenticated user

    Returns:
        OpenTelemetryDeployResponse indicating success or failure
    """
    try:
        # Check user permissions
        auth_user = (
            db.query(models.User).filter(models.User.userid == current_user).first()
        )
        if not auth_user:
            raise HTTPException(status_code=401, detail=error_user_not_found())

        if auth_user._role_cache is None:
            auth_user.load_role_cache(db)

        if not auth_user.has_role(SecurityRoles.STOP_OPENTELEMETRY_SERVICE):
            raise HTTPException(
                status_code=403,
                detail=_("Permission denied: STOP_OPENTELEMETRY_SERVICE role required"),
            )

        # Host data + the engine platform probe (SoftwarePackage) are
        # tenant-scoped; User RBAC (above) and the audit trail (below) are
        # server-global and stay on the bootstrap ``db`` session.
        with request_sessionmaker()() as tenant_session:
            # Validate host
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
                    detail=error_host_not_found_or_not_active(),
                )

            validate_host_approval_status(host)

            # Capture host scalars for audit/logging after the session closes.
            host_fqdn = host.fqdn

            # Engine path only -- see start endpoint above for rationale.
            # A platform with no plan gets its reason (409), not the 503 (28.16 G8).
            raise_if_otel_unsupported(host, tenant_session)
            engine_msg_id = try_engine_otel_service_control(
                host, "stop", tenant_session
            )
            if engine_msg_id is None:
                raise HTTPException(status_code=503, detail=_(_ENGINE_REQUIRED_DETAIL))

        AuditService.log(
            db=db,
            user_id=auth_user.id,
            username=current_user,
            action_type=ActionType.EXECUTE,
            entity_type=EntityType.HOST,
            entity_id=host_id,
            entity_name=host_fqdn,
            description=f"Requested OpenTelemetry stop for host {host_fqdn}",
            result=Result.SUCCESS,
            details={"dispatch_path": "engine_plan", "service_action": "stop"},
        )
        db.commit()

        logger.info(
            "Queued OpenTelemetry stop for host %s (FQDN: %s) via engine_plan",
            sanitize_log(host_id),
            host_fqdn,
        )

        return OpenTelemetryDeployResponse(
            success=True,
            message=_("OpenTelemetry stop command queued successfully"),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error stopping OpenTelemetry: %s", e)
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=_("Failed to stop OpenTelemetry: %s") % str(e),
        ) from e


@router.post(
    "/hosts/{host_id}/opentelemetry/restart",
    dependencies=[Depends(JWTBearer())],
    response_model=OpenTelemetryDeployResponse,
)
def restart_opentelemetry(
    host_id: str,
    db: Session = Depends(get_db),
    current_user=Depends(get_current_user),
):
    """
    Restart OpenTelemetry service on a host.

    Args:
        host_id: The ID of the host
        db: Database session
        current_user: Current authenticated user

    Returns:
        OpenTelemetryDeployResponse indicating success or failure
    """
    try:
        # Check user permissions
        auth_user = (
            db.query(models.User).filter(models.User.userid == current_user).first()
        )
        if not auth_user:
            raise HTTPException(status_code=401, detail=error_user_not_found())

        if auth_user._role_cache is None:
            auth_user.load_role_cache(db)

        if not auth_user.has_role(SecurityRoles.RESTART_OPENTELEMETRY_SERVICE):
            raise HTTPException(
                status_code=403,
                detail=_(
                    "Permission denied: RESTART_OPENTELEMETRY_SERVICE role required"
                ),
            )

        # Host data + the engine platform probe (SoftwarePackage) are
        # tenant-scoped; User RBAC (above) and the audit trail (below) are
        # server-global and stay on the bootstrap ``db`` session.
        with request_sessionmaker()() as tenant_session:
            # Validate host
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
                    detail=error_host_not_found_or_not_active(),
                )

            validate_host_approval_status(host)

            # Capture host scalars for audit/logging after the session closes.
            host_fqdn = host.fqdn

            # Engine path only -- see start endpoint above for rationale.
            # A platform with no plan gets its reason (409), not the 503 (28.16 G8).
            raise_if_otel_unsupported(host, tenant_session)
            engine_msg_id = try_engine_otel_service_control(
                host, "restart", tenant_session
            )
            if engine_msg_id is None:
                raise HTTPException(status_code=503, detail=_(_ENGINE_REQUIRED_DETAIL))

        AuditService.log(
            db=db,
            user_id=auth_user.id,
            username=current_user,
            action_type=ActionType.EXECUTE,
            entity_type=EntityType.HOST,
            entity_id=host_id,
            entity_name=host_fqdn,
            description=f"Requested OpenTelemetry restart for host {host_fqdn}",
            result=Result.SUCCESS,
            details={"dispatch_path": "engine_plan", "service_action": "restart"},
        )
        db.commit()

        logger.info(
            "Queued OpenTelemetry restart for host %s (FQDN: %s) via engine_plan",
            sanitize_log(host_id),
            host_fqdn,
        )

        return OpenTelemetryDeployResponse(
            success=True,
            message=_("OpenTelemetry restart command queued successfully"),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error restarting OpenTelemetry: %s", e)
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=_("Failed to restart OpenTelemetry: %s") % str(e),
        ) from e
