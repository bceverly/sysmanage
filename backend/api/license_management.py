# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Pro+ License Management API endpoints.

Provides API access to Pro+ license information and installation.
Health analysis and vulnerability scanning routes are provided by
the respective Cython modules via proplus_routes.py.
"""

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from backend.auth.auth_bearer import get_current_user
from backend.i18n import _, stored_message
from backend.licensing.license_service import license_service
from backend.persistence import db as db_module
from backend.persistence import models
from backend.persistence.db import get_db
from backend.services import server_restart
from backend.services.audit_service import ActionType, AuditService, EntityType
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.api.license_management")

router = APIRouter()


# =============================================================================
# LICENSE MANAGEMENT SCHEMAS
# =============================================================================


class LicenseInfoResponse(BaseModel):
    """Schema for license information response."""

    active: bool
    tier: Optional[str] = None
    license_id: Optional[str] = None
    features: Optional[List[str]] = None
    modules: Optional[List[str]] = None
    expires_at: Optional[str] = None
    customer_name: Optional[str] = None
    parent_hosts: Optional[int] = None
    child_hosts: Optional[int] = None


class LicenseInstallRequest(BaseModel):
    """Schema for license installation request."""

    license_key: str = Field(..., description="The Pro+ license key to install")


class LicenseInstallResponse(BaseModel):
    """Schema for license installation response."""

    success: bool
    message: str
    license_info: Optional[LicenseInfoResponse] = None


# =============================================================================
# LICENSE ENDPOINTS
# =============================================================================


@router.get("/license", response_model=LicenseInfoResponse)
def get_license_info(current_user: str = Depends(get_current_user)):
    """
    Get current Pro+ license information.

    Returns license details if Pro+ is active, or indicates Community Edition.
    """
    if not license_service.is_pro_plus_active:
        return LicenseInfoResponse(active=False)

    info = license_service.get_license_info()
    return LicenseInfoResponse(
        active=True,
        tier=info.get("tier"),
        license_id=info.get("license_id"),
        features=info.get("features"),
        modules=info.get("modules"),
        expires_at=info.get("expires_at"),
        customer_name=info.get("customer_name"),
        parent_hosts=info.get("parent_hosts"),
        child_hosts=info.get("child_hosts"),
    )


def _require_admin(current_user: str, denied: Optional[str] = None) -> None:
    """401 / 403 unless ``current_user`` is an administrator."""
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )
    with session_local() as session:
        user = (
            session.query(models.User)
            .filter(models.User.userid == current_user)
            .first()
        )
        if not user:
            raise HTTPException(status_code=401, detail=_("User not found"))

        if not user.is_admin:
            raise HTTPException(
                status_code=403,
                detail=denied
                or _("Administrator privileges required to install license"),
            )


@router.post("/license", response_model=LicenseInstallResponse)
async def install_license(
    request: LicenseInstallRequest,
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """
    Install a new Pro+ license key.

    Requires admin privileges.
    """
    # The admin check is a database query: in the thread pool, so it never
    # waits for a pooled connection on the event loop.
    await run_in_threadpool(_require_admin, current_user)

    # Install the license
    try:
        result = await license_service.install_license(request.license_key)
    except Exception as e:
        logger.exception("License installation error: %s", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=_("License installation failed"),
        ) from e

    if not result.valid:
        return LicenseInstallResponse(
            success=False,
            message=stored_message(result.error) or _("License validation failed"),
        )

    info = license_service.get_license_info()
    return LicenseInstallResponse(
        success=True,
        message=_("License installed successfully"),
        license_info=LicenseInfoResponse(
            active=True,
            tier=info.get("tier"),
            license_id=info.get("license_id"),
            features=info.get("features"),
            modules=info.get("modules"),
            expires_at=info.get("expires_at"),
            customer_name=info.get("customer_name"),
            parent_hosts=info.get("parent_hosts"),
            child_hosts=info.get("child_hosts"),
        ),
    )


# =============================================================================
# MODULE COMPATIBILITY (UI BANNER FALLBACK)
# =============================================================================


class ModuleCompatibilityEntry(BaseModel):
    """One Pro+ module that failed the migration-compatibility check."""

    module_code: str
    required_revision: str
    required_revision_human: Optional[str] = None
    current_revision: Optional[str] = None
    # "migration_pending": run the migrations.  "server_too_old": the required
    # revision is not one this server ships; only a newer server helps.
    # "restart_needed": migrated since the server started; restart it.
    kind: str = "migration_pending"


class PendingEngineUpdateEntry(BaseModel):
    """An engine update that waits for a newer SysManage server."""

    module_code: str
    version: Optional[str] = None
    required_revision: str
    kept_version: Optional[str] = None


class EngineRestartEntry(BaseModel):
    """An engine update on disk that only a restart of SysManage will run."""

    code: str
    loaded_version: str
    available_version: str
    # Why the live swap could not take it: an engine_swap.REASON_* code
    # (empty: nothing swaps engines in this process).
    reason: str = ""


class EngineSwapEntry(BaseModel):
    """The last live swap attempt of one engine in the answering worker."""

    code: str
    from_version: str
    to_version: str
    state: str  # "swapped" or "refused" (the old build stays in use)
    reason: str = ""  # engine_swap.REASON_* code when refused
    detail: str = ""  # English technical detail (as logged)
    at: str
    pid: int


class UnavailableEngineEntry(BaseModel):
    """An entitled engine the license server has no build of for this server."""

    code: str
    reason: str = "no_build_for_platform"
    message: str = ""  # the license server's English explanation (as logged)
    platform: str = ""
    architecture: str = ""
    python_version: str = ""
    # Whether an earlier build of it is loaded here (it stays in use).
    installed: bool = False


class ModuleCompatibilityResponse(BaseModel):
    """Pro+ modules that cannot load (or update) on this server's schema."""

    incompatibilities: List[ModuleCompatibilityEntry]
    pending_updates: List[PendingEngineUpdateEntry] = Field(default_factory=list)
    # Administrators only (empty for everyone else): engines downloaded after
    # startup, which only a restart of SysManage loads (ROADMAP 28.15).
    restart_pending: List[EngineRestartEntry] = Field(default_factory=list)
    # Administrators only: engines swapped in (or refused) while the server
    # ran, newest build per engine (ROADMAP 28.x, live engine swap).
    engine_swaps: List[EngineSwapEntry] = Field(default_factory=list)
    # Administrators only: entitled engines with no build for this server's
    # platform and Python version on the license server (2026-12-26).
    unavailable_engines: List[UnavailableEngineEntry] = Field(default_factory=list)
    # Administrators only (False / "" for everyone else): whether this host
    # has the restart helper a package installs (the "Restart SysManage now"
    # button works), whether a restart request is already waiting for it, and
    # the command to run by hand when there is no helper.
    restart_helper_available: bool = False
    restart_requested: bool = False
    restart_command: str = ""


def _unavailable_engines() -> List[UnavailableEngineEntry]:
    """The entitled engines the last version check found no build of."""
    # pylint: disable=import-outside-toplevel
    from backend.licensing import engine_unavailable
    from backend.licensing.module_loader import module_loader

    path = module_loader._get_modules_path()  # pylint: disable=protected-access
    return [
        UnavailableEngineEntry(
            code=entry["code"],
            reason=str(entry.get("reason", "")),
            message=str(entry.get("message", "")),
            platform=str(entry.get("platform", "")),
            architecture=str(entry.get("architecture", "")),
            python_version=str(entry.get("python_version", "")),
            installed=module_loader.is_module_loaded(entry["code"]),
        )
        for entry in engine_unavailable.load(path)
    ]


def _is_admin(session, current_user: str) -> bool:
    """Whether ``current_user`` is an administrator."""
    user = session.query(models.User).filter(models.User.userid == current_user).first()
    return bool(user and user.is_admin)


@router.get("/license/module-compat", response_model=ModuleCompatibilityResponse)
def get_module_compatibility(
    current_user: str = Depends(get_current_user),
):
    """
    Return any Pro+ modules whose declared minimum OSS alembic revision is
    above the current ``alembic_version`` row.

    The UI displays a banner when this list is non-empty, instructing the
    operator to run ``alembic upgrade head`` -- or, for ``kind ==
    "server_too_old"``, to upgrade the SysManage server, and for ``kind ==
    "restart_needed"`` (migrated since the server started), to restart it.  This is a fallback
    safety net -- the normal path is for migrations to be run as part of the
    upgrade procedure.  ``pending_updates`` lists engine updates that were
    not installed because they need a newer server; the installed version
    of each stays in use.  ``engine_swaps`` (administrators only) lists the
    engines swapped in while the server ran -- or refused, with the reason;
    ``restart_pending`` only the engine updates on disk that the live swap
    could not take and a restart would.  Each worker answers for the engines
    IT loaded, against the shared disk.
    """
    # pylint: disable=import-outside-toplevel
    from backend.licensing.engine_compat import get_pending_updates
    from backend.licensing.engine_restart import pending_restart
    from backend.licensing.engine_swap import swap_records
    from backend.licensing.migration_compat import refresh_incompatibilities

    with sessionmaker(bind=db_module.get_engine())() as session:
        incompatibilities = refresh_incompatibilities(session)
        admin = _is_admin(session, current_user)
    restart = pending_restart() if admin else []

    entries = [
        ModuleCompatibilityEntry(
            module_code=item.module_code,
            required_revision=item.required_revision,
            required_revision_human=item.required_revision_human,
            current_revision=item.current_revision,
            kind=item.kind,
        )
        for item in incompatibilities
    ]
    pending = [
        PendingEngineUpdateEntry(
            module_code=item.module_code,
            version=item.version,
            required_revision=item.required_revision,
            kept_version=item.kept_version,
        )
        for item in get_pending_updates()
    ]
    return ModuleCompatibilityResponse(
        incompatibilities=entries,
        pending_updates=pending,
        restart_pending=[
            EngineRestartEntry(
                code=item.code,
                loaded_version=item.loaded_version,
                available_version=item.available_version,
                reason=item.reason,
            )
            for item in restart
        ],
        engine_swaps=[
            EngineSwapEntry(**vars(item)) for item in (swap_records() if admin else [])
        ],
        unavailable_engines=_unavailable_engines() if admin else [],
        restart_helper_available=admin and server_restart.helper_installed(),
        restart_requested=admin and server_restart.request_pending(),
        restart_command=server_restart.restart_command() if admin else "",
    )


# =============================================================================
# RESTART SYSMANAGE (ENGINE-UPDATE BANNER)
# =============================================================================


class ServerRestartResponse(BaseModel):
    """A restart request handed to the host's restart helper."""

    request_id: str
    message: str


def _request_restart(current_user: str, db: Session) -> str:
    """Admin check, the request file, then the audit entry (thread pool)."""
    _require_admin(
        current_user, _("Administrator privileges required to restart SysManage")
    )
    try:
        request_id = server_restart.write_request(current_user)
    except server_restart.RestartHelperMissing as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_(
                "This server has no restart helper installed. Restart SysManage "
                "on the server with: %(command)s"
            )
            % {"command": server_restart.restart_command()},
        ) from exc
    except server_restart.RestartAlreadyPending as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_("A restart of SysManage has already been requested."),
        ) from exc
    except OSError as exc:
        logger.exception("Could not write the restart request: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=_("Could not request the restart; see the server log for details"),
        ) from exc
    logger.warning(
        "Restart of SysManage requested by %s (request %s)", current_user, request_id
    )
    user = db.query(models.User).filter(models.User.userid == current_user).first()
    AuditService.log(
        db=db,
        user_id=getattr(user, "id", None),
        username=current_user,
        action_type=ActionType.EXECUTE,
        entity_type=EntityType.SETTING,
        entity_name="SysManage server",
        description="Requested a restart of SysManage to load downloaded engine updates",
        details={"request_id": request_id},
    )
    return request_id


@router.post(
    "/license/restart-server",
    response_model=ServerRestartResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def request_server_restart(
    db: Session = Depends(get_db),
    current_user: str = Depends(get_current_user),
):
    """
    Ask the host to restart SysManage (administrators only).

    The server does not restart itself: it writes a request file that the
    root-side restart helper installed by the package picks up
    (backend/services/server_restart.py).  409 when no helper is installed
    or a request is already waiting.
    """
    request_id = await run_in_threadpool(_request_restart, current_user, db)
    return ServerRestartResponse(
        request_id=request_id,
        message=_("SysManage will restart within about a minute."),
    )
