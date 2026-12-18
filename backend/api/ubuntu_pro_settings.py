# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module houses the API routes for Ubuntu Pro settings management in SysManage.
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, validator
from sqlalchemy.orm import Session, sessionmaker

from backend.api.role_required import role_required
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence import db as db_module
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import fleet_four_eyes, ubuntu_pro_key_hold
from backend.services.audit_service import AuditService, EntityType
from backend.services.dispatch_audit import audit_sent
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

logger = logging.getLogger(__name__)

router = APIRouter()
queue_ops = QueueOperations()


MAX_KEY_LENGTH = 128


def _public(settings) -> "UbuntuProSettingsResponse":
    """The settings as the client sees them: whether a key is set, never the
    key."""
    return UbuntuProSettingsResponse(
        id=str(settings.id),
        has_master_key=bool(settings.master_key),
        organization_name=settings.organization_name,
        auto_attach_enabled=bool(settings.auto_attach_enabled),
        created_at=settings.created_at,
        updated_at=settings.updated_at,
    )


class UbuntuProSettingsResponse(BaseModel):
    """Response model for Ubuntu Pro settings."""

    id: str
    # The key itself never leaves the server (ROADMAP 28.5): it used to be
    # returned to every signed-in user.  Always None; kept so older clients
    # that read the field see "not shown".
    master_key: Optional[str] = None
    has_master_key: bool = False
    organization_name: Optional[str] = None
    auto_attach_enabled: bool = False
    created_at: datetime
    updated_at: datetime

    @validator("id", pre=True)
    def convert_uuid_to_string(cls, value):  # pylint: disable=no-self-argument
        """Convert UUID objects to strings."""
        if isinstance(value, uuid.UUID):
            return str(value)
        return value

    class Config:
        from_attributes = True


class UbuntuProSettingsUpdate(BaseModel):
    """Request model for updating Ubuntu Pro settings."""

    master_key: Optional[str] = None
    organization_name: Optional[str] = None
    auto_attach_enabled: Optional[bool] = None

    @validator("master_key")
    def validate_master_key(cls, master_key):  # pylint: disable=no-self-argument
        """Validate the master key format if provided."""
        if master_key is not None and master_key.strip() == "":
            return None
        if master_key is not None:
            # Basic validation - should start with 'C' for contract-based keys
            if not master_key.startswith("C"):
                raise ValueError(
                    _("Ubuntu Pro key must start with 'C' for contract-based keys")
                )
            # Key should be at least 24 characters long
            if len(master_key) < 24:
                raise ValueError(_("Ubuntu Pro key appears to be too short"))
            # Stored encrypted in 255 characters
            if len(master_key) > MAX_KEY_LENGTH:
                raise ValueError(_("Ubuntu Pro key appears to be too long"))
        return master_key

    @validator("organization_name")
    def validate_organization_name(
        cls, organization_name
    ):  # pylint: disable=no-self-argument
        """Validate organization name."""
        if organization_name is not None and organization_name.strip() == "":
            return None
        if organization_name is not None and len(organization_name) > 255:
            raise ValueError(_("Organization name must be 255 characters or less"))
        return organization_name


@router.get("/", response_model=UbuntuProSettingsResponse)
def get_ubuntu_pro_settings(
    db: Session = Depends(get_tenant_db), dependencies=Depends(JWTBearer())
):
    """Get current Ubuntu Pro settings."""
    try:
        # Phase 13.1: the Ubuntu Pro settings record is tenant-scoped, so the
        # "get-or-create singleton" now routes to the active tenant's database
        # via ``get_tenant_db`` -- each tenant gets its own singleton (intended).
        # Inert in collapsed/single-tenant mode (same engine as get_db).
        # Get or create the singleton settings record
        settings = db.query(models.UbuntuProSettings).first()

        if not settings:
            # Create default settings if they don't exist
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            settings = models.UbuntuProSettings(
                auto_attach_enabled=False,
                created_at=now,
                updated_at=now,
            )
            db.add(settings)
            db.commit()

        return _public(settings)

    except Exception as e:
        logger.exception("Error getting Ubuntu Pro settings: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to retrieve Ubuntu Pro settings"),
        ) from e


@router.put("/", response_model=UbuntuProSettingsResponse)
def update_ubuntu_pro_settings(
    settings_update: UbuntuProSettingsUpdate,
    db_session: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Update Ubuntu Pro settings."""
    # Authorization is resolved on the MAIN engine by require_authenticated_user
    # (user/role data is server-global); the audit trail also stays on the main
    # engine, while the settings data routes to the tenant engine via db_session.
    if not current_user.has_role(SecurityRoles.CHANGE_UBUNTU_PRO_MASTER_KEY):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: CHANGE_UBUNTU_PRO_MASTER_KEY role required"),
        )
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )

    try:
        # Get or create the singleton settings record
        settings = db_session.query(models.UbuntuProSettings).first()

        if not settings:
            # Create new settings record
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            settings = models.UbuntuProSettings(
                master_key=settings_update.master_key,
                organization_name=settings_update.organization_name,
                auto_attach_enabled=settings_update.auto_attach_enabled or False,
                created_at=now,
                updated_at=now,
            )
            db_session.add(settings)
        else:
            # Update existing settings
            # Note: master_key can be None (to clear it), so we check if it was provided in the request
            if (
                hasattr(settings_update, "master_key")
                and "master_key" in settings_update.__fields_set__
            ):
                settings.master_key = settings_update.master_key
            if settings_update.organization_name is not None:
                settings.organization_name = settings_update.organization_name
            if settings_update.auto_attach_enabled is not None:
                settings.auto_attach_enabled = settings_update.auto_attach_enabled

            settings.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)

        db_session.commit()
        db_session.refresh(settings)

        logger.info(
            "Ubuntu Pro settings updated: organization=%s, has_master_key=%s, auto_attach=%s",
            sanitize_log(settings.organization_name),
            settings.master_key is not None,
            sanitize_log(settings.auto_attach_enabled),
        )

        # Log audit entry for settings update on the MAIN engine (audit trail
        # is server-global).
        with session_local() as audit_session:
            AuditService.log_update(
                db=audit_session,
                entity_type=EntityType.CONFIGURATION,
                entity_name="Ubuntu Pro Settings",
                user_id=current_user.id,
                username=current_user.userid,
                entity_id=str(settings.id),
                details={
                    "organization_name": settings.organization_name,
                    "has_master_key": settings.master_key is not None,
                    "auto_attach_enabled": settings.auto_attach_enabled,
                },
            )

        return _public(settings)

    except Exception as e:
        logger.exception("Error updating Ubuntu Pro settings: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to update Ubuntu Pro settings"),
        ) from e


@router.delete(
    "/master-key",
    dependencies=[role_required(SecurityRoles.CHANGE_UBUNTU_PRO_MASTER_KEY)],
)
def clear_master_key(
    db: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Clear the stored Ubuntu Pro master key."""
    # Authorization/identity is resolved on the MAIN engine by
    # require_authenticated_user (user data is server-global); the audit trail
    # also stays on the main engine, while the settings data routes to the
    # tenant engine via db.
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )

    try:
        settings = db.query(models.UbuntuProSettings).first()

        if settings:
            settings.master_key = None
            settings.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
            db.commit()

            logger.info("Ubuntu Pro master key cleared")

            # Log audit entry for master key deletion on the MAIN engine.
            with session_local() as audit_session:
                AuditService.log_delete(
                    db=audit_session,
                    entity_type=EntityType.CONFIGURATION,
                    entity_name="Ubuntu Pro Master Key",
                    user_id=current_user.id,
                    username=current_user.userid,
                    entity_id=str(settings.id),
                )

            return {"message": _("Master key cleared successfully")}

        return {"message": _("No settings found to clear")}

    except Exception as e:
        logger.exception("Error clearing Ubuntu Pro master key: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to clear master key"),
        ) from e


@router.get("/master-key/status")
def get_master_key_status(
    db: Session = Depends(get_tenant_db), dependencies=Depends(JWTBearer())
):
    """Get the status of the master key (exists or not) without exposing the key."""
    try:
        settings = db.query(models.UbuntuProSettings).first()

        has_master_key = settings is not None and settings.master_key is not None
        organization_name = settings.organization_name if settings else None

        return {
            "has_master_key": has_master_key,
            "organization_name": organization_name,
            "auto_attach_enabled": (
                settings.auto_attach_enabled if settings else False
            ),
        }

    except Exception as e:
        logger.exception("Error getting master key status: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to get master key status"),
        ) from e


class UbuntuProEnrollmentRequest(BaseModel):
    """Request model for Ubuntu Pro enrollment."""

    host_ids: list[str]
    use_master_key: bool = True
    custom_key: Optional[str] = None

    @validator("host_ids")
    def validate_host_ids(cls, host_ids):  # pylint: disable=no-self-argument
        """Validate host IDs list."""
        if not host_ids:
            raise ValueError(_("At least one host must be specified"))
        return host_ids

    @validator("custom_key")
    def validate_custom_key(
        cls, custom_key, values
    ):  # pylint: disable=no-self-argument
        """Validate custom key if not using master key."""
        if not values.get("use_master_key", True) and not custom_key:
            raise ValueError(_("Custom key must be provided when not using master key"))
        if custom_key and not custom_key.startswith("C"):
            raise ValueError(
                _("Ubuntu Pro key must start with 'C' for contract-based keys")
            )
        return custom_key


def _require_attach_role(current_user) -> None:
    """Enrolling attaches every listed host: refuse a caller without
    ATTACH_UBUNTU_PRO (ROADMAP 28.1: this route checked no role)."""
    if not current_user.has_role(SecurityRoles.ATTACH_UBUNTU_PRO):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: ATTACH_UBUNTU_PRO role required"),
        )


# Four-eyes for fleet-wide power (28.5, Bryan 2026-12-18): an enrollment
# aimed at more hosts than the tenant's threshold waits for a second person
# holding Attach Ubuntu Pro.  A custom key waits in OpenBAO, never in the
# database (services/ubuntu_pro_key_hold).
UBUNTU_PRO_ENROLL = "ubuntu_pro"


def _master_key(db: Session):
    settings = db.query(models.UbuntuProSettings).first()
    if not settings or not settings.master_key:
        raise HTTPException(
            status_code=400,
            detail=_("No master key configured. Please configure a master key first."),
        )
    return settings


def _active_hosts(db: Session, host_ids) -> dict:
    """The tenant's active hosts among ``host_ids``, keyed by str(id).
    One query rather than per-id ``.first()`` (Phase 6 N+1 audit)."""
    return {
        str(h.id): h
        for h in db.query(models.Host)
        .filter(models.Host.id.in_(host_ids), models.Host.active.is_(True))
        .all()
    }


def _send_attach(db: Session, host, key: str, organization) -> dict:
    """Queue one host's attach; its result row."""
    from backend.websocket.messages import (  # pylint: disable=import-outside-toplevel
        create_command_message,
    )

    try:
        command_message = create_command_message(
            "ubuntu_pro_attach", {"token": key, "organization": organization}
        )
        queue_ops.enqueue_message(
            message_type="command",
            message_data=command_message,
            direction=QueueDirection.OUTBOUND,
            host_id=host.id,
            db=db,
        )
    except (ConnectionError, ValueError, RuntimeError):
        logger.exception(
            "Failed to send the Ubuntu Pro enrollment command to host %s",
            sanitize_log(str(host.id)),
        )
        return {
            "host_id": str(host.id),
            "hostname": host.fqdn,
            "success": False,
            "error": _("Failed to send enrollment command"),
        }
    return {
        "host_id": str(host.id),
        "hostname": host.fqdn,
        "success": True,
        "message": _("Ubuntu Pro enrollment initiated"),
    }


def _enroll(  # pylint: disable=too-many-arguments
    db: Session, current_user, host_ids, *, use_master_key: bool, key: Optional[str]
) -> dict:
    """Queue the attach for each active host; the key is never audited."""
    settings = _master_key(db) if use_master_key else None
    enrollment_key = settings.master_key if settings else key
    organization = bool(settings) and settings.organization_name
    active = _active_hosts(db, host_ids)
    results = []
    for host_id in host_ids:
        host = active.get(str(host_id))
        if not host:
            results.append(
                {
                    "host_id": host_id,
                    "success": False,
                    "error": _("Host not found or inactive"),
                }
            )
            continue
        row = _send_attach(db, host, enrollment_key, organization)
        row["host_id"] = host_id
        results.append(row)
    db.commit()
    # 28.2: enroll wrote no audit entry.  The key is never audited.
    enrolled = [r for r in results if r.get("success")]
    audit_sent(
        db,
        current_user,
        f"Requested Ubuntu Pro enrollment of {len(enrolled)} hosts",
        entity_name=f"{len(enrolled)} hosts",
        details={
            "host_ids": [str(r["host_id"]) for r in enrolled],
            "use_master_key": bool(use_master_key),
        },
    )
    return {"results": results}


def _hold(db: Session, current_user, request: "UbuntuProEnrollmentRequest"):
    """Hold the enrollment above the threshold (its custom key into
    OpenBAO first), or None to enroll now."""
    hosts = list(_active_hosts(db, request.host_ids))
    if not fleet_four_eyes.would_hold(hosts):
        return None
    if request.use_master_key:
        _master_key(db)  # refused now, not after a second person approved
    stored = {"host_ids": hosts, "use_master_key": bool(request.use_master_key)}
    if not request.use_master_key:
        stored["key_ref"] = ubuntu_pro_key_hold.store(request.custom_key)
    try:
        return fleet_four_eyes.hold(
            db,
            current_user,
            kind=UBUNTU_PRO_ENROLL,
            host_ids=hosts,
            request=stored,
            name=None,
        )
    except Exception:
        ubuntu_pro_key_hold.delete(stored.get("key_ref"))
        raise


@router.post("/enroll")
def enroll_hosts_in_ubuntu_pro(
    request: UbuntuProEnrollmentRequest,
    db: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Enroll specified hosts in Ubuntu Pro using master key or custom key."""
    _require_attach_role(current_user)
    # Validate request: if not using master key, custom key must be provided
    if not request.use_master_key and not request.custom_key:
        raise HTTPException(
            status_code=422,
            detail=_("Custom key must be provided when not using master key"),
        )
    try:
        held = _hold(db, current_user, request)
        if held is not None:
            return held
        return _enroll(
            db,
            current_user,
            request.host_ids,
            use_master_key=request.use_master_key,
            key=request.custom_key,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error enrolling hosts in Ubuntu Pro: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to initiate Ubuntu Pro enrollment"),
        ) from e


def _perform_held(db: Session, current_user, stored: dict) -> dict:
    """Approving a held enrollment: the stored hosts, as the approver, with
    the master key as it is now or the key kept in OpenBAO."""
    key = None
    if not stored.get("use_master_key"):
        key = ubuntu_pro_key_hold.read(stored["key_ref"])
    return _enroll(
        db,
        current_user,
        stored["host_ids"],
        use_master_key=bool(stored.get("use_master_key")),
        key=key,
    )


fleet_four_eyes.register(
    UBUNTU_PRO_ENROLL,
    role=SecurityRoles.ATTACH_UBUNTU_PRO,
    denied=lambda: _("Permission denied: ATTACH_UBUNTU_PRO role required"),
    perform=_perform_held,
    closed=lambda stored: ubuntu_pro_key_hold.delete(stored.get("key_ref")),
)
