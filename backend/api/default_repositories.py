# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module houses the API routes for default repository settings management in SysManage.
Default repositories are applied to new hosts when they are approved, based on their
operating system and package manager.
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, validator
from sqlalchemy.orm import Session, sessionmaker

from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence import db as db_module
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import fleet_rate_hold, os_family
from backend.services.audit_service import AuditService, EntityType
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket.messages import create_command_message
from backend.websocket.queue_manager import (
    Priority,
    QueueDirection,
    server_queue_manager,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def apply_repository_to_host(
    db_session: Session, host: models.Host, repository_url: str, action: str = "add"
):
    """
    Apply a repository add or delete operation to a specific host.

    Args:
        db_session: Database session
        host: Host model instance
        repository_url: Repository URL/identifier to add or remove
        action: "add" or "delete"
    """
    try:
        if action == "add":
            command_type = "add_third_party_repository"
            parameters = {
                "repository": repository_url,
                "url": None,
            }
        elif action == "delete":
            command_type = "delete_third_party_repositories"
            parameters = {"repositories": [{"name": repository_url}]}
        else:
            logger.error("Invalid action '%s' for apply_repository_to_host", action)
            return

        # Create the command message
        message = create_command_message(
            command_type="generic_command",
            parameters={
                "command_type": command_type,
                "parameters": parameters,
            },
        )

        # Queue the message
        server_queue_manager.enqueue_message(
            message_type="command",
            message_data=message,
            direction=QueueDirection.OUTBOUND,
            host_id=str(host.id),
            priority=Priority.NORMAL,
            db=db_session,
        )

        logger.info(
            "Queued %s repository command for host %s: %s",
            action,
            host.fqdn,
            sanitize_log(repository_url),
        )

    except Exception as e:
        logger.exception(
            "Failed to queue %s repository command for host %s: %s",
            action,
            host.fqdn,
            e,
        )


def host_matches_os_name(host, os_name: str) -> bool:
    """Does a settings OS name ("Ubuntu", "RHEL", "Ubuntu 25.04") mean ``host``?"""
    if os_family.matches_name(os_family.os_family(host), os_name):
        return True
    release = host.platform_release or ""
    wanted = (os_name or "").strip()
    return bool(wanted) and (release.startswith(wanted) or host.platform == wanted)


def hosts_matching_os(db_session: Session, os_name: str) -> list:
    """Every approved host with a matching OS, through the shared resolver
    ("RHEL" matches "Red Hat Enterprise 9.4", "Rocky Linux" matches "Rocky
    9.5"); a versioned name ("Ubuntu 25.04") still matches by release prefix
    (28.16 G10)."""
    return [
        host
        for host in db_session.query(models.Host)
        .filter(models.Host.approval_status == "approved")
        .all()
        if host_matches_os_name(host, os_name)
    ]


def _hold_before_commit(db_session: Session, os_name: str) -> None:
    """The four-eyes rate hold, checked before the setting is committed: the
    hosts it is pushed to next could hold the request, and a held request
    must have written nothing (Bryan's decision 24, 2026-12-18)."""
    fleet_rate_hold.hold_before_commit(
        db_session, [host.id for host in hosts_matching_os(db_session, os_name)]
    )


def apply_repository_to_matching_hosts(
    db_session: Session, os_name: str, repository_url: str, action: str = "add"
):
    """
    Apply a repository operation to all hosts matching the given OS name.

    Args:
        db_session: Database session
        os_name: Operating system name (e.g., "Ubuntu", "Ubuntu 25.04")
        repository_url: Repository URL/identifier
        action: "add" or "delete"
    """
    try:
        hosts = hosts_matching_os(db_session, os_name)

        logger.info(
            "Found %d hosts matching OS '%s' for repository %s",
            len(hosts),
            sanitize_log(os_name),
            action,
        )

        # Queue commands for each host
        for host in hosts:
            apply_repository_to_host(db_session, host, repository_url, action)

    except Exception as e:
        logger.exception(
            "Error applying repository to matching hosts for OS '%s': %s",
            sanitize_log(os_name),
            e,
        )


def apply_default_repositories_to_host(db_session: Session, host: models.Host):
    """
    Apply all default repositories for a host's operating system.
    Called when a new host is approved.

    Args:
        db_session: Database session
        host: Host model instance
    """
    try:
        os_name = host.platform_release or host.platform

        if not os_name:
            logger.warning(
                "Host %s has no platform information, skipping default repository application",
                host.fqdn,
            )
            return

        # Default repositories whose OS name means this host's OS (the
        # table is small; matched in Python by the shared resolver, 28.16 G10).
        default_repos = [
            repo
            for repo in db_session.query(models.DefaultRepository).all()
            if host_matches_os_name(host, repo.os_name)
        ]

        if not default_repos:
            logger.info(
                "No default repositories found for OS '%s', host %s",
                os_name,
                host.fqdn,
            )
            return

        logger.info(
            "Applying %d default repositories to newly approved host %s (OS: %s)",
            len(default_repos),
            host.fqdn,
            os_name,
        )

        # Queue add commands for each default repository
        for repo in default_repos:
            apply_repository_to_host(
                db_session, host, repo.repository_url, action="add"
            )

    except Exception as e:
        logger.exception(
            "Error applying default repositories to host %s: %s", host.fqdn, e
        )


# Supported operating systems grouped by type
OS_PACKAGE_MANAGERS = {
    # Linux distributions
    "Ubuntu": ["APT", "snap", "flatpak"],
    "Debian": ["APT", "snap", "flatpak"],
    "RHEL": ["dnf", "yum", "flatpak"],
    "CentOS": ["dnf", "yum", "flatpak"],
    "CentOS Stream": ["dnf", "yum", "flatpak"],
    "Fedora": ["dnf", "flatpak"],
    "Rocky Linux": ["dnf", "yum", "flatpak"],
    "AlmaLinux": ["dnf", "yum", "flatpak"],
    "Oracle Linux": ["dnf", "yum", "flatpak"],
    "openSUSE": ["zypper", "flatpak"],
    "SLES": ["zypper"],
    # BSD variants
    "FreeBSD": ["pkg"],
    "OpenBSD": ["pkg_add"],
    "NetBSD": ["pkgin"],
    # macOS
    "macOS": ["homebrew"],
    # Windows
    "Windows": ["winget", "chocolatey"],
}


class DefaultRepositoryResponse(BaseModel):
    """Response model for default repository."""

    id: str
    os_name: str
    package_manager: str
    repository_url: str
    created_at: datetime
    created_by: Optional[str] = None

    @validator("id", "created_by", pre=True)
    def convert_uuid_to_string(cls, value):  # pylint: disable=no-self-argument
        """Convert UUID objects to strings."""
        if isinstance(value, uuid.UUID):
            return str(value)
        return value

    class Config:
        from_attributes = True


class DefaultRepositoryCreate(BaseModel):
    """Request model for creating a default repository."""

    os_name: str
    package_manager: str
    repository_url: str

    @validator("os_name")
    def validate_os_name(cls, os_name):  # pylint: disable=no-self-argument
        """Validate OS name."""
        if not os_name or os_name.strip() == "":
            raise ValueError(_("OS name is required"))
        if os_name.strip() not in OS_PACKAGE_MANAGERS:
            raise ValueError(_("Unsupported operating system: %s") % os_name)
        return os_name.strip()

    @validator("package_manager")
    def validate_package_manager(
        cls, package_manager, values
    ):  # pylint: disable=no-self-argument
        """Validate package manager."""
        if not package_manager or package_manager.strip() == "":
            raise ValueError(_("Package manager is required"))
        os_name = values.get("os_name", "").strip()
        if os_name and os_name in OS_PACKAGE_MANAGERS:
            valid_managers = OS_PACKAGE_MANAGERS[os_name]
            if package_manager.strip() not in valid_managers:
                raise ValueError(
                    _(
                        "Invalid package manager '%(package_manager)s' for OS "
                        "'%(os_name)s'. Valid options: %(valid_options)s"
                    )
                    % {
                        "package_manager": package_manager,
                        "os_name": os_name,
                        "valid_options": ", ".join(valid_managers),
                    }
                )
        return package_manager.strip()

    @validator("repository_url")
    def validate_repository_url(
        cls, repository_url
    ):  # pylint: disable=no-self-argument
        """Validate repository URL."""
        if not repository_url or repository_url.strip() == "":
            raise ValueError(_("Repository URL is required"))
        if len(repository_url) > 1000:
            raise ValueError(_("Repository URL must be 1000 characters or less"))
        return repository_url.strip()


class OSPackageManagersResponse(BaseModel):
    """Response model for OS and package manager options."""

    operating_systems: List[str]
    package_managers: dict


@router.get("/os-options", response_model=OSPackageManagersResponse)
def get_os_options(
    dependencies=Depends(JWTBearer()),
):
    """Get available operating systems and their package managers."""
    return OSPackageManagersResponse(
        operating_systems=sorted(OS_PACKAGE_MANAGERS.keys()),
        package_managers=OS_PACKAGE_MANAGERS,
    )


@router.get("/by-os/{os_name}", response_model=List[DefaultRepositoryResponse])
def get_default_repositories_by_os(
    os_name: str,
    db_session: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Get default repositories for a specific operating system."""
    # Authorization is resolved on the MAIN engine by require_authenticated_user
    # (user/role data is server-global); the default-repository data routes to
    # the active tenant's engine via ``db_session``.
    if not current_user.has_role(SecurityRoles.VIEW_DEFAULT_REPOSITORIES):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: VIEW_DEFAULT_REPOSITORIES role required"),
        )

    try:
        repositories = (
            db_session.query(models.DefaultRepository)
            .filter(models.DefaultRepository.os_name == os_name)
            .order_by(models.DefaultRepository.package_manager)
            .all()
        )
        return repositories

    except Exception as e:
        logger.exception(
            "Error getting default repositories for OS %s: %s", sanitize_log(os_name), e
        )
        raise HTTPException(
            status_code=500,
            detail=_("Failed to retrieve default repositories"),
        ) from e


@router.get("/", response_model=List[DefaultRepositoryResponse])
def get_default_repositories(
    db_session: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Get all default repositories."""
    # Authorization is resolved on the MAIN engine by require_authenticated_user
    # (user/role data is server-global); the default-repository data routes to
    # the active tenant's engine via ``db_session``.
    if not current_user.has_role(SecurityRoles.VIEW_DEFAULT_REPOSITORIES):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: VIEW_DEFAULT_REPOSITORIES role required"),
        )

    try:
        repositories = (
            db_session.query(models.DefaultRepository)
            .order_by(
                models.DefaultRepository.os_name,
                models.DefaultRepository.package_manager,
            )
            .all()
        )
        return repositories

    except Exception as e:
        logger.exception("Error getting default repositories: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to retrieve default repositories"),
        ) from e


@router.post("/", response_model=DefaultRepositoryResponse, status_code=201)
def create_default_repository(
    repo_data: DefaultRepositoryCreate,
    request: Request,
    db_session: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Create a new default repository."""
    # Authorization is resolved on the MAIN engine by require_authenticated_user
    # (user/role data is server-global); the default-repository data routes to
    # the active tenant's engine via ``db_session``.
    if not current_user.has_role(SecurityRoles.ADD_DEFAULT_REPOSITORY):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: ADD_DEFAULT_REPOSITORY role required"),
        )
    auth_user_id = current_user.id
    # Audit trail is server-global; route it to the MAIN engine.
    audit_session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )

    try:
        # Create new default repository
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        new_repo = models.DefaultRepository(
            os_name=repo_data.os_name,
            package_manager=repo_data.package_manager,
            repository_url=repo_data.repository_url,
            created_at=now,
            created_by=auth_user_id,
        )
        db_session.add(new_repo)
        _hold_before_commit(db_session, repo_data.os_name)
        db_session.commit()
        db_session.refresh(new_repo)

        logger.info(
            "Default repository created: %s/%s - %s",
            sanitize_log(repo_data.os_name),
            sanitize_log(repo_data.package_manager),
            sanitize_log(repo_data.repository_url),
        )

        # Log audit entry
        with audit_session_local() as audit_session:
            AuditService.log_create(
                db=audit_session,
                entity_type=EntityType.REPOSITORY,
                entity_name=f"Default Repository for {repo_data.os_name}/{repo_data.package_manager}",
                user_id=auth_user_id,
                username=current_user.userid,
                entity_id=str(new_repo.id),
                details={
                    "os_name": repo_data.os_name,
                    "package_manager": repo_data.package_manager,
                    "repository_url": repo_data.repository_url,
                },
                ip_address=request.client.host if request.client else None,
            )

        # Apply this repository to all existing hosts with matching OS
        apply_repository_to_matching_hosts(
            db_session, repo_data.os_name, repo_data.repository_url, action="add"
        )

        # Commit to ensure queued messages are persisted
        db_session.commit()

        return new_repo

    except Exception as e:
        logger.exception("Error creating default repository: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to create default repository"),
        ) from e


@router.delete("/{repo_id}")
def delete_default_repository(
    repo_id: str,
    request: Request,
    db_session: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
    current_user=Depends(require_authenticated_user),
):
    """Delete a default repository."""
    # Authorization is resolved on the MAIN engine by require_authenticated_user
    # (user/role data is server-global); the default-repository data routes to
    # the active tenant's engine via ``db_session``.
    if not current_user.has_role(SecurityRoles.REMOVE_DEFAULT_REPOSITORY):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: REMOVE_DEFAULT_REPOSITORY role required"),
        )
    auth_user_id = current_user.id
    # Audit trail is server-global; route it to the MAIN engine.
    audit_session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=db_module.get_engine()
    )

    try:
        # Parse UUID
        try:
            repo_uuid = uuid.UUID(repo_id)
        except ValueError as e:
            raise HTTPException(
                status_code=400,
                detail=_("Invalid repository ID format"),
            ) from e

        # Find the repository
        repo = (
            db_session.query(models.DefaultRepository)
            .filter(models.DefaultRepository.id == repo_uuid)
            .first()
        )

        if not repo:
            raise HTTPException(
                status_code=404,
                detail=_("Default repository not found"),
            )

        # Store info for audit log before deletion
        repo_os_name = repo.os_name
        repo_package_manager = repo.package_manager
        repo_url = repo.repository_url

        _hold_before_commit(db_session, repo_os_name)
        db_session.delete(repo)
        db_session.commit()

        logger.info(
            "Default repository deleted: %s/%s - %s",
            repo_os_name,
            repo_package_manager,
            repo_url,
        )

        # Log audit entry
        with audit_session_local() as audit_session:
            AuditService.log_delete(
                db=audit_session,
                entity_type=EntityType.REPOSITORY,
                entity_name=f"Default Repository for {repo_os_name}/{repo_package_manager}",
                user_id=auth_user_id,
                username=current_user.userid,
                entity_id=repo_id,
                details={
                    "os_name": repo_os_name,
                    "package_manager": repo_package_manager,
                    "repository_url": repo_url,
                },
                ip_address=request.client.host if request.client else None,
            )

        # Remove this repository from all existing hosts with matching OS
        apply_repository_to_matching_hosts(
            db_session, repo_os_name, repo_url, action="delete"
        )

        # Commit to ensure queued messages are persisted
        db_session.commit()

        return {"message": _("Default repository deleted successfully")}

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(
            "Error deleting default repository %s: %s", sanitize_log(repo_id), e
        )
        raise HTTPException(
            status_code=500,
            detail=_("Failed to delete default repository"),
        ) from e
