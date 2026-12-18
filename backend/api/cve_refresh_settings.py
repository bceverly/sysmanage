# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
API routes for CVE database refresh settings management in SysManage.

Phase 11.4 -- every route here is gated on the Pro+ ``vuln_engine`` module
being loaded.  When it isn't, the route returns 402 with a license-upgrade
message; when it is, the route delegates the cron / fetch-plan / apply-plan
heavy lifting into the engine (mirrors the Phase 10.6 upgrade-profile →
``automation_engine`` migration).  The OSS-side
``backend.vulnerability.cve_refresh_service`` is preserved as a thin
delegator that the existing ``test_cve_refresh_service`` suite still
exercises, but at runtime every route lands in the engine.
"""

import logging
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, validator
from sqlalchemy.orm import Session

from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import N_, _, stored_message
from backend.licensing.module_loader import module_loader
from backend.persistence import models
from backend.persistence.partitions import get_shared_db
from backend.services.audit_service import AuditService, EntityType
from backend.utils.verbosity_logger import sanitize_log
from backend.vulnerability import cve_refresh_interval
from backend.vulnerability.cve_refresh_service import (
    CVE_SOURCES,
    CveRefreshError,
    cve_refresh_service,
)

logger = logging.getLogger(__name__)


def _refresh_running() -> str:
    """Refresh now while another refresh (usually the scheduled one) runs."""
    return _(
        "A CVE database refresh is already running. Wait for it to finish, "
        "then refresh again if needed."
    )


router = APIRouter()


def _check_vuln_engine_module():
    """Refuse the request when the Pro+ ``vuln_engine`` module isn't loaded.

    Phase 11.4 moved CVE feed config (cron evaluation, refresh-plan and
    apply-plan builders, source validation) into the engine.  Without it
    loaded, the OSS routes have no business logic to execute, so they
    short-circuit with a 402.  Mirrors the Phase 10.6
    ``upgrade_profiles._check_automation_module`` pattern.
    """
    engine = module_loader.get_module("vuln_engine")
    if engine is None:
        raise HTTPException(
            status_code=402,
            detail=_(
                "CVE feed management requires a SysManage Professional+ license. "
                "Please upgrade to access this feature."
            ),
        )
    return engine


# Error message constants
ERROR_USER_NOT_FOUND = N_("User not found")
ERROR_ADMIN_REQUIRED = N_("Permission denied: Administrator role required")


# Response Models


class CveSourceInfo(BaseModel):
    """Information about a CVE data source."""

    name: str
    description: str
    enabled_by_default: bool


class CveRefreshSettingsResponse(BaseModel):
    """Response model for CVE refresh settings."""

    id: str
    enabled: bool
    refresh_interval_hours: int
    enabled_sources: List[str]
    has_nvd_api_key: bool
    # The interval follows the threat models (cve_refresh_interval) unless
    # an interval was picked; what automatic would choose, and why.
    interval_automatic: bool = True
    recommended_interval_hours: int = 24
    recommended_reason: str = "no_model"
    last_refresh_at: Optional[datetime] = None
    next_refresh_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime

    @validator("id", pre=True)
    def convert_uuid_to_string(cls, value):  # pylint: disable=no-self-argument
        """Convert UUID to string."""
        if isinstance(value, uuid.UUID):
            return str(value)
        return value

    class Config:
        from_attributes = True


class CveRefreshSettingsUpdate(BaseModel):
    """Request model for updating CVE refresh settings."""

    enabled: Optional[bool] = None
    refresh_interval_hours: Optional[int] = None
    # True: follow the threat models again.  An interval sent without it is
    # a choice, and switches automatic off.
    interval_automatic: Optional[bool] = None
    enabled_sources: Optional[List[str]] = None
    nvd_api_key: Optional[str] = None

    @validator("refresh_interval_hours")
    def validate_interval(cls, value):  # pylint: disable=no-self-argument
        """Validate refresh interval."""
        if value is not None:
            if value < 1:
                raise ValueError(_("Refresh interval must be at least 1 hour"))
            if value > 168:
                raise ValueError(_("Refresh interval cannot exceed 168 hours (1 week)"))
        return value

    @validator("enabled_sources")
    def validate_sources(cls, value):  # pylint: disable=no-self-argument
        """Validate enabled sources."""
        if value is not None:
            for source in value:
                if source not in CVE_SOURCES:
                    raise ValueError(_("Invalid CVE source: %s") % source)
        return value


class DatabaseStatsResponse(BaseModel):
    """Response model for CVE database statistics."""

    total_cves: int
    total_package_mappings: int
    severity_counts: Dict[str, int]
    last_refresh_at: Optional[datetime] = None
    next_refresh_at: Optional[datetime] = None
    last_successful_ingestion: Optional[Dict[str, Any]] = None


class IngestionLogResponse(BaseModel):
    """Response model for ingestion log entries."""

    id: str
    source: str
    started_at: datetime
    completed_at: Optional[datetime] = None
    status: str
    vulnerabilities_processed: Optional[int] = None
    packages_processed: Optional[int] = None
    error_message: Optional[str] = None

    @validator("id", pre=True)
    def convert_uuid_to_string(cls, value):  # pylint: disable=no-self-argument
        """Convert UUID to string."""
        if isinstance(value, uuid.UUID):
            return str(value)
        return value

    class Config:
        from_attributes = True


class RefreshResultResponse(BaseModel):
    """Response model for refresh operation results."""

    started_at: str
    completed_at: Optional[str] = None
    sources: Dict[str, Any]
    total_vulnerabilities: int
    total_packages: int
    errors: List[str]


# API Endpoints


@router.get("/sources", response_model=Dict[str, CveSourceInfo])
def get_available_sources(dependencies=Depends(JWTBearer())):
    """Get list of available CVE data sources."""
    _check_vuln_engine_module()
    return {
        source_id: CveSourceInfo(
            name=source_info["name"],
            # i18n: dynamic -- each description is marked with N_() in cve_sources.py
            description=_(source_info["description"]),
            enabled_by_default=source_info["enabled_by_default"],
        )
        for source_id, source_info in CVE_SOURCES.items()
    }


def _settings_response(settings) -> CveRefreshSettingsResponse:
    hours, reason = cve_refresh_interval.recommended()
    return CveRefreshSettingsResponse(
        id=str(settings.id),
        enabled=settings.enabled,
        refresh_interval_hours=settings.refresh_interval_hours,
        enabled_sources=settings.enabled_sources or [],
        has_nvd_api_key=settings.nvd_api_key is not None,
        interval_automatic=bool(getattr(settings, "interval_automatic", False)),
        recommended_interval_hours=hours,
        recommended_reason=reason,
        last_refresh_at=settings.last_refresh_at,
        next_refresh_at=settings.next_refresh_at,
        created_at=settings.created_at,
        updated_at=settings.updated_at,
    )


def _set_interval_mode(db, settings, update: "CveRefreshSettingsUpdate") -> None:
    """Automatic again, or a picked interval that ends automatic."""
    if update.interval_automatic:
        settings.interval_automatic = True
        cve_refresh_interval.apply_automatic(settings)
    elif (
        update.refresh_interval_hours is not None or update.interval_automatic is False
    ):
        settings.interval_automatic = False
    else:
        return
    db.commit()


@router.get("/settings", response_model=CveRefreshSettingsResponse)
def get_cve_refresh_settings(
    db: Session = Depends(get_shared_db), dependencies=Depends(JWTBearer())
):
    """Get current CVE refresh settings."""
    _check_vuln_engine_module()
    try:
        return _settings_response(cve_refresh_service.get_settings(db))
    except Exception as e:
        logger.exception("Error getting CVE refresh settings: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to retrieve CVE refresh settings"),
        ) from e


@router.put("/settings", response_model=CveRefreshSettingsResponse)
def update_cve_refresh_settings(
    settings_update: CveRefreshSettingsUpdate,
    db: Session = Depends(get_shared_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(get_current_user),
):
    """Update CVE refresh settings."""
    _check_vuln_engine_module()
    # Check user permissions
    auth_user = db.query(models.User).filter(models.User.userid == current_user).first()
    if not auth_user:
        raise HTTPException(status_code=401, detail=_(ERROR_USER_NOT_FOUND))

    # Require admin role for CVE settings
    if not auth_user.is_admin:
        raise HTTPException(
            status_code=403,
            detail=_(ERROR_ADMIN_REQUIRED),
        )

    try:
        settings = cve_refresh_service.update_settings(
            db,
            enabled=settings_update.enabled,
            refresh_interval_hours=settings_update.refresh_interval_hours,
            enabled_sources=settings_update.enabled_sources,
            nvd_api_key=settings_update.nvd_api_key,
        )
        _set_interval_mode(db, settings, settings_update)

        # Log audit entry
        AuditService.log_update(
            db=db,
            entity_type=EntityType.SETTING,
            entity_name="CVE Refresh Settings",
            user_id=auth_user.id,
            username=current_user,
            entity_id=str(settings.id),
            details={
                "enabled": settings.enabled,
                "refresh_interval_hours": settings.refresh_interval_hours,
                "interval_automatic": bool(
                    getattr(settings, "interval_automatic", False)
                ),
                "enabled_sources": settings.enabled_sources,
                "has_nvd_api_key": settings.nvd_api_key is not None,
            },
        )

        return _settings_response(settings)
    except ValueError as e:
        # vuln_engine's own validation (interval range, unknown source):
        # written for the operator.
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.exception("Error updating CVE refresh settings: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to update CVE refresh settings"),
        ) from e


@router.get("/stats", response_model=DatabaseStatsResponse)
def get_database_stats(
    db: Session = Depends(get_shared_db), dependencies=Depends(JWTBearer())
):
    """Get CVE database statistics."""
    _check_vuln_engine_module()
    try:
        stats = cve_refresh_service.get_database_stats(db)
        return DatabaseStatsResponse(**stats)
    except Exception as e:
        logger.exception("Error getting CVE database stats: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to retrieve CVE database statistics"),
        ) from e


@router.get("/history", response_model=List[IngestionLogResponse])
def get_ingestion_history(
    limit: int = 10,
    db: Session = Depends(get_shared_db),
    dependencies=Depends(JWTBearer()),
):
    """Get CVE ingestion history."""
    _check_vuln_engine_module()
    try:
        if limit < 1 or limit > 100:
            raise HTTPException(
                status_code=400, detail=_("Limit must be between 1 and 100")
            )

        logs = cve_refresh_service.get_ingestion_history(db, limit)
        return [
            IngestionLogResponse(
                id=str(log.id),
                source=log.source,
                started_at=log.started_at,
                completed_at=log.completed_at,
                status=log.status,
                vulnerabilities_processed=log.vulnerabilities_processed,
                packages_processed=log.packages_processed,
                error_message=stored_message(log.error_message),
            )
            for log in logs
        ]
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error getting CVE ingestion history: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to retrieve CVE ingestion history"),
        ) from e


def _refresh_single_source(db: Session, source: str) -> RefreshResultResponse:
    """Refresh one named source; 409 while another refresh is running."""
    settings = cve_refresh_service.get_settings(db)
    result = cve_refresh_service.refresh_source_now(db, source, settings.nvd_api_key)
    if result is None:
        raise HTTPException(status_code=409, detail=_refresh_running())
    return RefreshResultResponse(
        started_at=datetime.now().isoformat(),
        completed_at=datetime.now().isoformat(),
        sources={source: {"status": "success", **result}},
        total_vulnerabilities=result.get("vulnerabilities_processed", 0),
        total_packages=result.get("packages_processed", 0),
        errors=[],
    )


def _refresh_each_source(
    db: Session, src: str, nvd_api_key: Optional[str], outcome: Dict[str, Any]
) -> None:
    """Refresh ``src`` into ``outcome``; a failure is recorded, not raised,
    so one source failing never stops the others.  409 only when the
    scheduled refresh is running before any source has run."""
    sources = outcome["sources"]
    try:
        src_result = cve_refresh_service.refresh_source_now(db, src, nvd_api_key)
    except HTTPException:
        raise
    except Exception as src_e:
        # The cause (a feed URL, an HTTP or database error) stays in the
        # server log; the response names the source and says where to look.
        logger.exception("CVE refresh failed for source %s: %s", src, src_e)
        failed = _("Source %s failed; see the server log for details") % src
        sources[src] = {"status": "error", "error": failed}
        outcome["errors"].append(failed)
        return
    if src_result is None:
        if not sources:  # the scheduled refresh is running
            raise HTTPException(status_code=409, detail=_refresh_running())
        sources[src] = {"status": "skipped", "error": _refresh_running()}
        return
    sources[src] = {"status": "success", **src_result}
    outcome["vulns"] += src_result.get("vulnerabilities_processed", 0)
    outcome["pkgs"] += src_result.get("packages_processed", 0)


def _refresh_enabled_sources(db: Session) -> RefreshResultResponse:
    """Refresh each enabled source individually so that one source failure
    does not prevent the remaining sources from running."""
    settings = cve_refresh_service.get_settings(db)
    enabled_sources = settings.enabled_sources or list(CVE_SOURCES.keys())
    started_at = datetime.now().isoformat()
    outcome: Dict[str, Any] = {"sources": {}, "errors": [], "vulns": 0, "pkgs": 0}
    for src in enabled_sources:
        _refresh_each_source(db, src, settings.nvd_api_key, outcome)
    return RefreshResultResponse(
        started_at=started_at,
        completed_at=datetime.now().isoformat(),
        sources=outcome["sources"],
        total_vulnerabilities=outcome["vulns"],
        total_packages=outcome["pkgs"],
        errors=outcome["errors"],
    )


def _require_admin(db: Session, current_user):
    """The signed-in user's row; 401 when unknown, 403 when not an admin."""
    auth_user = db.query(models.User).filter(models.User.userid == current_user).first()
    if not auth_user:
        raise HTTPException(status_code=401, detail=_(ERROR_USER_NOT_FOUND))
    if not auth_user.is_admin:
        raise HTTPException(
            status_code=403,
            detail=_(ERROR_ADMIN_REQUIRED),
        )
    return auth_user


@router.post("/refresh", response_model=RefreshResultResponse)
def trigger_cve_refresh(
    background_tasks: BackgroundTasks,
    source: Optional[str] = None,
    db: Session = Depends(get_shared_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(get_current_user),
):
    """
    Trigger a CVE database refresh.

    If source is specified, only refresh from that source.
    Otherwise, refresh from all enabled sources.

    A plain ``def``: FastAPI runs it in its thread pool, and each refresh runs
    on the engine's own event loop, one refresh at a time (``refresh_source_now``).  It downloads feeds and
    writes the CVE database for minutes; on the server's event loop, its
    blocking database calls would stall every other request meanwhile.
    """
    _check_vuln_engine_module()
    # Check user permissions - require admin for CVE refresh
    _require_admin(db, current_user)

    if source and source not in CVE_SOURCES:
        raise HTTPException(
            status_code=400, detail=_("Invalid CVE source: %s") % source
        )

    try:
        # Run the refresh (this can take a while)
        if source:
            return _refresh_single_source(db, source)
        return _refresh_enabled_sources(db)
    except HTTPException:
        raise
    except CveRefreshError as e:
        logger.exception("CVE refresh failed (source=%s)", sanitize_log(source))
        raise HTTPException(
            status_code=500,
            detail=_("CVE refresh failed; see the server log for details"),
        ) from e
    except Exception as e:
        logger.exception("Error triggering CVE refresh: %s", e)
        raise HTTPException(
            status_code=500, detail=_("Failed to trigger CVE refresh")
        ) from e


@router.delete("/nvd-api-key")
def clear_nvd_api_key(
    db: Session = Depends(get_shared_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(get_current_user),
):
    """Clear the stored NVD API key."""
    _check_vuln_engine_module()
    # Check user permissions - require admin
    auth_user = db.query(models.User).filter(models.User.userid == current_user).first()
    if not auth_user:
        raise HTTPException(status_code=401, detail=_(ERROR_USER_NOT_FOUND))

    if not auth_user.is_admin:
        raise HTTPException(
            status_code=403,
            detail=_(ERROR_ADMIN_REQUIRED),
        )

    try:
        settings = cve_refresh_service.get_settings(db)
        settings.nvd_api_key = None
        db.commit()

        # Log audit entry
        AuditService.log_delete(
            db=db,
            entity_type=EntityType.SETTING,
            entity_name="NVD API Key",
            user_id=auth_user.id,
            username=current_user,
            entity_id=str(settings.id),
        )

        return {"message": _("NVD API key cleared successfully")}

    except Exception as e:
        # Log error without exception details to avoid potential credential leakage
        logger.exception("Error clearing NVD API key", exc_info=True)
        raise HTTPException(
            status_code=500, detail=_("Failed to clear NVD API key")
        ) from e
