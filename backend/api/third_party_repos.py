# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
API routes for third-party repository management in SysManage.
Provides endpoints for listing, adding, and deleting third-party repositories.
"""

import logging
import asyncio
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from backend.api.error_constants import (
    error_agent_privileged_required,
    error_host_not_found_or_not_active,
)
from backend.auth.auth_bearer import (
    JWTBearer,
    get_current_user,
    require_authenticated_user,
)
from backend.i18n import _, run_in_executor_with_language
from backend.persistence import db as db_module
from backend.persistence.models import (
    Host,
    ThirdPartyRepository as ThirdPartyRepositoryModel,
)
from backend.persistence.partitions import get_request_engine, get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services.audit_service import AuditService, EntityType
from backend.websocket.messages import create_command_message
from backend.websocket.queue_manager import (
    Priority,
    QueueDirection,
    server_queue_manager,
)
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

# Authenticated router for third-party repository management
router = APIRouter(dependencies=[Depends(JWTBearer())])


class ThirdPartyRepository(BaseModel):
    """Repository information model for API responses."""

    name: str
    type: str
    url: str
    enabled: bool
    file_path: Optional[str] = None


class RepositoryListResponse(BaseModel):
    """Response model for repository list."""

    success: bool
    repositories: List[ThirdPartyRepository]
    count: int


class AddRepositoryRequest(BaseModel):
    """Request model for adding a repository."""

    repository: str
    url: Optional[str] = None  # Required for Zypper/OBS repositories
    # FreeBSD pkg (28.6, 2026-12-20): the signature pkg checks the
    # repository with -- a public key file or a fingerprints directory, a
    # root-owned path on the host -- unless ``allow_unsigned`` explicitly
    # marks it an internal, unsigned repository.  The agent enforces the
    # same rule; checking here too answers a FreeBSD request at once.
    signature_type: Optional[Literal["pubkey", "fingerprints"]] = None
    signature_path: Optional[str] = Field(default=None, max_length=255)
    allow_unsigned: bool = False


class AddRepositoryResponse(BaseModel):
    """Response model for adding a repository."""

    success: bool
    message: str


class DeleteRepositoriesRequest(BaseModel):
    """Request model for deleting repositories."""

    repositories: List[dict]  # List of repository objects to delete


class DeleteRepositoriesResponse(BaseModel):
    """Response model for deleting repositories."""

    success: bool
    message: str
    results: Optional[List[dict]] = None


class EnableDisableRepositoriesRequest(BaseModel):
    """Request model for enabling/disabling repositories."""

    repositories: List[dict]  # List of repository objects to enable/disable


class EnableDisableRepositoriesResponse(BaseModel):
    """Response model for enabling/disabling repositories."""

    success: bool
    message: str


def _list_third_party_repositories_sync(host_id: str, tenant_id=None):
    """
    Synchronous helper function to retrieve third-party repositories.
    This runs in a thread pool to avoid blocking the event loop.

    Phase 13.1: routes to the active tenant's database when multi-tenancy is
    enabled.  ``tenant_id`` is captured by the async caller because the active-
    tenant ContextVar does not cross the thread-pool boundary.  Server scope /
    single-tenant (``tenant_id is None``) keeps using the main engine, so the
    existing tests are unaffected.
    """
    # Get a fresh session
    bind = (
        db_module.get_engine() if tenant_id is None else get_request_engine(tenant_id)
    )
    session_local = sessionmaker(autocommit=False, autoflush=False, bind=bind)

    with session_local() as db:
        # Validate host exists and is active
        host = (
            db.query(Host)
            .filter(
                Host.id == host_id,
                Host.active.is_(True),
                Host.approval_status == "approved",
            )
            .first()
        )

        if not host:
            raise HTTPException(
                status_code=404,
                detail=error_host_not_found_or_not_active(),
            )

        # Check if host has privileged mode enabled
        if not host.is_agent_privileged:
            raise HTTPException(
                status_code=403,
                detail=error_agent_privileged_required(),
            )

        # Queue message to request fresh repository data from agent
        command_message = create_command_message(
            command_type="generic_command",
            parameters={
                "command_type": "list_third_party_repositories",
                "parameters": {},
            },
        )

        server_queue_manager.enqueue_message(
            message_type="command",
            message_data=command_message,
            direction=QueueDirection.OUTBOUND,
            host_id=host_id,
            priority=Priority.NORMAL,
            db=db,
        )

        # Commit the session to persist the queued message
        db.commit()

        # Query third-party repositories from database

        repositories = (
            db.query(ThirdPartyRepositoryModel)
            .filter(ThirdPartyRepositoryModel.host_id == host_id)
            .all()
        )

        # Convert database objects to response model
        repo_list = [
            ThirdPartyRepository(
                name=repo.name,
                type=repo.type,
                url=repo.url or "",
                enabled=repo.enabled,
                file_path=repo.file_path,
            )
            for repo in repositories
        ]

        return RepositoryListResponse(
            success=True,
            repositories=repo_list,
            count=len(repo_list),
        )


@router.get("/hosts/{host_id}/third-party-repos", response_model=RepositoryListResponse)
async def list_third_party_repositories(
    host_id: str,
    current_user: str = Depends(get_current_user),
):
    """
    List all third-party repositories for a specific host.

    Requires the host to be approved and active.
    Runs the database query in a thread pool to avoid blocking the event loop.
    """
    # Capture the active tenant HERE, in the request's async context -- the
    # ContextVar won't be visible inside the thread-pool worker below.
    from backend.persistence.tenant_context import get_active_tenant

    tenant_id = get_active_tenant()
    try:
        # Run the synchronous database operation in a thread pool
        loop = asyncio.get_event_loop()
        return await run_in_executor_with_language(
            loop, None, _list_third_party_repositories_sync, host_id, tenant_id
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(
            "Failed to list third-party repositories (host_id=%s)",
            sanitize_log(host_id),
        )
        raise HTTPException(
            status_code=500,
            detail=_("Failed to list third-party repositories"),
        ) from e


def _require_freebsd_signature(host, request: AddRepositoryRequest) -> None:
    """A FreeBSD repository is signed (type and key path) or explicitly
    unsigned; anything else is a 400 before it is queued."""
    if (getattr(host, "platform", None) or "").lower() != "freebsd":
        return
    if request.signature_type and (request.signature_path or "").strip():
        return
    if request.allow_unsigned and not request.signature_type:
        return
    raise HTTPException(
        status_code=400,
        detail=_(
            "A FreeBSD repository needs a signature type (pubkey or fingerprints) "
            "and a key path, or must be explicitly marked as an unsigned "
            "internal repository"
        ),
    )


@router.post("/hosts/{host_id}/third-party-repos", response_model=AddRepositoryResponse)
def add_third_party_repository(
    host_id: str,
    request: AddRepositoryRequest,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """
    Add a third-party repository to a specific host.

    Requires ADD_THIRD_PARTY_REPOSITORY permission and privileged agent mode.
    """
    try:
        # Authorization is resolved on the MAIN engine by
        # require_authenticated_user (user/role data is server-global); the audit
        # trail also stays on the main engine, while the repository data routes to
        # the tenant engine via ``db``.
        if not current_user.has_role(SecurityRoles.ADD_THIRD_PARTY_REPOSITORY):
            raise HTTPException(
                status_code=403,
                detail=_("Permission denied: ADD_THIRD_PARTY_REPOSITORY role required"),
            )

        # Validate host exists and is active
        host = (
            db.query(Host)
            .filter(
                Host.id == host_id,
                Host.active.is_(True),
                Host.approval_status == "approved",
            )
            .first()
        )

        if not host:
            raise HTTPException(
                status_code=404,
                detail=error_host_not_found_or_not_active(),
            )

        # Check if host has privileged mode enabled
        if not host.is_agent_privileged:
            raise HTTPException(
                status_code=403,
                detail=error_agent_privileged_required(),
            )

        # Validate repository identifier
        if not request.repository:
            raise HTTPException(
                status_code=400,
                detail=_("Repository identifier is required"),
            )

        _require_freebsd_signature(host, request)

        # Create command message to add repository
        command_message = create_command_message(
            command_type="generic_command",
            parameters={
                "command_type": "add_third_party_repository",
                "parameters": {
                    "repository": request.repository,
                    "url": request.url,
                    "signature_type": request.signature_type,
                    "signature_path": request.signature_path,
                    "allow_unsigned": request.allow_unsigned,
                },
            },
        )

        # Queue the message
        server_queue_manager.enqueue_message(
            message_type="command",
            message_data=command_message,
            direction=QueueDirection.OUTBOUND,
            host_id=host_id,
            priority=Priority.NORMAL,
            db=db,
        )

        # Commit the session to persist the queued message
        db.commit()

        # Audit logging stays on the MAIN engine.
        session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )
        with session_local() as session:
            # Log audit entry for repository addition
            AuditService.log_create(
                db=session,
                entity_type=EntityType.REPOSITORY,
                entity_name=request.repository,
                user_id=current_user.id,
                username=current_user.userid,
                details={
                    "host_id": host_id,
                    "host_name": host.fqdn,
                    "repository": request.repository,
                    "url": request.url,
                    "signature_type": request.signature_type,
                    "signature_path": request.signature_path,
                    "allow_unsigned": request.allow_unsigned,
                },
            )

        return AddRepositoryResponse(
            success=True,
            message=_("Repository add request queued successfully"),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(
            "Failed to queue repository addition (host_id=%s)", sanitize_log(host_id)
        )
        raise HTTPException(
            status_code=500,
            detail=_("Failed to queue repository addition"),
        ) from e


@router.delete(
    "/hosts/{host_id}/third-party-repos", response_model=DeleteRepositoriesResponse
)
def delete_third_party_repositories(  # NOSONAR
    host_id: str,
    request: DeleteRepositoriesRequest,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """
    Delete third-party repositories from a specific host.

    Requires DELETE_THIRD_PARTY_REPOSITORY permission and privileged agent mode.
    Supports batch deletion of multiple repositories.
    """
    try:
        # Authorization is resolved on the MAIN engine by
        # require_authenticated_user (user/role data is server-global); the audit
        # trail also stays on the main engine, while the repository data routes to
        # the tenant engine via ``db``.
        if not current_user.has_role(SecurityRoles.DELETE_THIRD_PARTY_REPOSITORY):
            raise HTTPException(
                status_code=403,
                detail=_(
                    "Permission denied: DELETE_THIRD_PARTY_REPOSITORY role required"
                ),
            )

        # Validate host exists and is active
        host = (
            db.query(Host)
            .filter(
                Host.id == host_id,
                Host.active.is_(True),
                Host.approval_status == "approved",
            )
            .first()
        )

        if not host:
            raise HTTPException(
                status_code=404,
                detail=error_host_not_found_or_not_active(),
            )

        # Check if host has privileged mode enabled
        if not host.is_agent_privileged:
            raise HTTPException(
                status_code=403,
                detail=error_agent_privileged_required(),
            )

        # Validate repositories list
        if not request.repositories:
            raise HTTPException(
                status_code=400,
                detail=_("No repositories specified for deletion"),
            )

        # Import the model for database operations
        from backend.persistence.models import (
            ThirdPartyRepository as ThirdPartyRepositoryModel,
        )

        # Bulk-delete with two queries (one per discriminator) rather
        # than one DELETE per repo -- the previous loop issued 1 query
        # per repository (flagged in the Phase 6 N+1 audit).
        file_paths = [
            r["file_path"] for r in request.repositories if r.get("file_path")
        ]
        names_only = [
            r["name"]
            for r in request.repositories
            if r.get("name") and not r.get("file_path")
        ]

        if file_paths:
            db.query(ThirdPartyRepositoryModel).filter(
                ThirdPartyRepositoryModel.host_id == host_id,
                ThirdPartyRepositoryModel.file_path.in_(file_paths),
            ).delete(synchronize_session=False)

        if names_only:
            db.query(ThirdPartyRepositoryModel).filter(
                ThirdPartyRepositoryModel.host_id == host_id,
                ThirdPartyRepositoryModel.name.in_(names_only),
            ).delete(synchronize_session=False)

        # Create command message to delete repositories on the agent
        command_message = create_command_message(
            command_type="generic_command",
            parameters={
                "command_type": "delete_third_party_repositories",
                "parameters": {
                    "repositories": request.repositories,
                },
            },
        )

        # Queue the message
        server_queue_manager.enqueue_message(
            message_type="command",
            message_data=command_message,
            direction=QueueDirection.OUTBOUND,
            host_id=host_id,
            priority=Priority.NORMAL,
            db=db,
        )

        # Commit both the database deletions and the queued message
        db.commit()

        # Audit logging stays on the MAIN engine.
        session_local_audit = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )
        with session_local_audit() as session:
            # Log audit entry for repository deletion
            for repo in request.repositories:
                AuditService.log_delete(
                    db=session,
                    entity_type=EntityType.REPOSITORY,
                    entity_name=repo.get("name", "Unknown"),
                    user_id=current_user.id,
                    username=current_user.userid,
                    details={
                        "host_id": host_id,
                        "host_name": host.fqdn,
                        "repository": repo,
                    },
                )

        return DeleteRepositoriesResponse(
            success=True,
            message=_("Repository deletion request queued successfully"),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(
            "Failed to queue repository deletion (host_id=%s)", sanitize_log(host_id)
        )
        raise HTTPException(
            status_code=500,
            detail=_("Failed to queue repository deletion"),
        ) from e


@router.post(
    "/hosts/{host_id}/third-party-repos/enable",
    response_model=EnableDisableRepositoriesResponse,
)
def enable_third_party_repositories(
    host_id: str,
    request: EnableDisableRepositoriesRequest,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """
    Enable third-party repositories on a specific host.

    Requires ENABLE_THIRD_PARTY_REPOSITORY permission and privileged agent mode.
    """
    try:
        # Authorization is resolved on the MAIN engine by
        # require_authenticated_user (user/role data is server-global); the audit
        # trail also stays on the main engine, while the repository data routes to
        # the tenant engine via ``db``.
        if not current_user.has_role(SecurityRoles.ENABLE_THIRD_PARTY_REPOSITORY):
            raise HTTPException(
                status_code=403,
                detail=_(
                    "Permission denied: ENABLE_THIRD_PARTY_REPOSITORY role required"
                ),
            )

        # Validate host exists and is active
        host = (
            db.query(Host)
            .filter(
                Host.id == host_id,
                Host.active.is_(True),
                Host.approval_status == "approved",
            )
            .first()
        )

        if not host:
            raise HTTPException(
                status_code=404,
                detail=error_host_not_found_or_not_active(),
            )

        # Check if host has privileged mode enabled
        if not host.is_agent_privileged:
            raise HTTPException(
                status_code=403,
                detail=error_agent_privileged_required(),
            )

        # Validate repositories list
        if not request.repositories:
            raise HTTPException(
                status_code=400,
                detail=_("No repositories specified"),
            )

        # Create command message to enable repositories
        command_message = create_command_message(
            command_type="generic_command",
            parameters={
                "command_type": "enable_third_party_repositories",
                "parameters": {
                    "repositories": request.repositories,
                },
            },
        )

        # Queue the message
        server_queue_manager.enqueue_message(
            message_type="command",
            message_data=command_message,
            direction=QueueDirection.OUTBOUND,
            host_id=host_id,
            priority=Priority.NORMAL,
            db=db,
        )

        # Commit the session to persist the queued message
        db.commit()

        # Audit logging stays on the MAIN engine.
        session_local_audit = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )
        with session_local_audit() as session:
            # Log audit entry for repository enable
            for repo in request.repositories:
                AuditService.log_update(
                    db=session,
                    entity_type=EntityType.REPOSITORY,
                    entity_name=repo.get("name", "Unknown"),
                    user_id=current_user.id,
                    username=current_user.userid,
                    details={
                        "host_id": host_id,
                        "host_name": host.fqdn,
                        "repository": repo,
                        "action": "enable",
                    },
                )

        return EnableDisableRepositoriesResponse(
            success=True,
            message=_("Repository enable request queued successfully"),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(
            "Failed to queue repository enable (host_id=%s)", sanitize_log(host_id)
        )
        raise HTTPException(
            status_code=500,
            detail=_("Failed to queue repository enable"),
        ) from e


@router.post(
    "/hosts/{host_id}/third-party-repos/disable",
    response_model=EnableDisableRepositoriesResponse,
)
def disable_third_party_repositories(
    host_id: str,
    request: EnableDisableRepositoriesRequest,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """
    Disable third-party repositories on a specific host.

    Requires DISABLE_THIRD_PARTY_REPOSITORY permission and privileged agent mode.
    """
    try:
        # Authorization is resolved on the MAIN engine by
        # require_authenticated_user (user/role data is server-global); the audit
        # trail also stays on the main engine, while the repository data routes to
        # the tenant engine via ``db``.
        if not current_user.has_role(SecurityRoles.DISABLE_THIRD_PARTY_REPOSITORY):
            raise HTTPException(
                status_code=403,
                detail=_(
                    "Permission denied: DISABLE_THIRD_PARTY_REPOSITORY role required"
                ),
            )

        # Validate host exists and is active
        host = (
            db.query(Host)
            .filter(
                Host.id == host_id,
                Host.active.is_(True),
                Host.approval_status == "approved",
            )
            .first()
        )

        if not host:
            raise HTTPException(
                status_code=404,
                detail=error_host_not_found_or_not_active(),
            )

        # Check if host has privileged mode enabled
        if not host.is_agent_privileged:
            raise HTTPException(
                status_code=403,
                detail=error_agent_privileged_required(),
            )

        # Validate repositories list
        if not request.repositories:
            raise HTTPException(
                status_code=400,
                detail=_("No repositories specified"),
            )

        # Create command message to disable repositories
        command_message = create_command_message(
            command_type="generic_command",
            parameters={
                "command_type": "disable_third_party_repositories",
                "parameters": {
                    "repositories": request.repositories,
                },
            },
        )

        # Queue the message
        server_queue_manager.enqueue_message(
            message_type="command",
            message_data=command_message,
            direction=QueueDirection.OUTBOUND,
            host_id=host_id,
            priority=Priority.NORMAL,
            db=db,
        )

        # Commit the session to persist the queued message
        db.commit()

        # Audit logging stays on the MAIN engine.
        session_local_audit = sessionmaker(
            autocommit=False, autoflush=False, bind=db_module.get_engine()
        )
        with session_local_audit() as session:
            # Log audit entry for repository disable
            for repo in request.repositories:
                AuditService.log_update(
                    db=session,
                    entity_type=EntityType.REPOSITORY,
                    entity_name=repo.get("name", "Unknown"),
                    user_id=current_user.id,
                    username=current_user.userid,
                    details={
                        "host_id": host_id,
                        "host_name": host.fqdn,
                        "repository": repo,
                        "action": "disable",
                    },
                )

        return EnableDisableRepositoriesResponse(
            success=True,
            message=_("Repository disable request queued successfully"),
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(
            "Failed to queue repository disable (host_id=%s)", sanitize_log(host_id)
        )
        raise HTTPException(
            status_code=500,
            detail=_("Failed to queue repository disable"),
        ) from e
