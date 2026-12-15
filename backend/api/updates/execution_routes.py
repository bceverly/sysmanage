# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""API routes for executing package updates."""

import logging
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, desc

from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.api.child_host_utils import load_user_on_main
from backend.persistence import models
from backend.persistence.partitions import request_sessionmaker
from backend.security.roles import SecurityRoles
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket.messages import create_command_message
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

from .models import UpdateExecutionRequest

logger = logging.getLogger(__name__)
router = APIRouter()
queue_ops = QueueOperations()


def command_package(update) -> dict:
    """One package of an apply_updates command."""
    package = {
        "package_name": update.package_name,
        "bundle_id": update.bundle_id,
        "package_manager": update.package_manager,
        # The agent reports each upgrade with them; without them an agent
        # before 2026-11-26 called a good pkg / Homebrew upgrade a failure.
        "current_version": update.current_version,
        "available_version": update.available_version,
    }
    if update.package_manager == "fwupd":
        # fwupd installs by device; agents read it as device_id (bundle_id
        # is where the server stores it).
        package["device_id"] = update.bundle_id
    return package


@router.post("/execute")
def execute_updates(  # NOSONAR
    request: UpdateExecutionRequest,
    dependencies=Depends(JWTBearer()),
    current_user: str = Depends(get_current_user),
):
    """Execute package updates on specified hosts."""
    try:
        # Check if user has permission to apply software updates
        session_factory = request_sessionmaker()
        with session_factory() as session:
            # Users are server-global: never look one up on a tenant session.
            user = load_user_on_main(current_user)

            if not user.has_role(SecurityRoles.APPLY_SOFTWARE_UPDATE):
                raise HTTPException(
                    status_code=403,
                    detail=_("Permission denied: APPLY_SOFTWARE_UPDATE role required"),
                )

        logger.info(
            "Received update execution request: host_ids=%s, package_names=%s, package_managers=%s",
            sanitize_log(request.host_ids),
            sanitize_log(request.package_names),
            sanitize_log(request.package_managers),
        )
        with session_factory() as session:
            results = []

            # Bulk-fetch active hosts and their pending PackageUpdates
            # in two queries rather than 2 per host (flagged in the
            # Phase 6 N+1 audit).  Dicts are keyed by str(id) so they
            # match the request payload's UUID strings.
            active_hosts_by_id = {
                str(h.id): h
                for h in session.query(models.Host)
                .filter(
                    models.Host.id.in_(request.host_ids),
                    models.Host.active.is_(True),
                )
                .all()
            }
            updates_filter = and_(
                models.PackageUpdate.host_id.in_(request.host_ids),
                models.PackageUpdate.package_name.in_(request.package_names),
            )
            if request.package_managers:
                updates_filter = and_(
                    updates_filter,
                    models.PackageUpdate.package_manager.in_(request.package_managers),
                )
            updates_by_host: dict = {}
            for upd in session.query(models.PackageUpdate).filter(updates_filter).all():
                updates_by_host.setdefault(str(upd.host_id), []).append(upd)

            for host_id in request.host_ids:
                host = active_hosts_by_id.get(str(host_id))

                if not host:
                    results.append(
                        {
                            "host_id": host_id,
                            "success": False,
                            "error": _("Host not found or inactive"),
                        }
                    )
                    continue

                # Phase 17.3: image-mode (bootc / rpm-ostree) hosts don't apply
                # package updates -- the OS is an atomic image. Stage/apply the
                # image instead (Image Mode tab). Skip rather than dispatch.
                if getattr(host, "is_image_mode", False):
                    results.append(
                        {
                            "host_id": host_id,
                            "hostname": host.fqdn,
                            "success": False,
                            "error": _(
                                "This is an image-mode host; update the OS image "
                                "instead of applying package updates."
                            ),
                        }
                    )
                    continue

                updates = updates_by_host.get(str(host_id), [])

                if not updates:
                    results.append(
                        {
                            "host_id": host_id,
                            "hostname": host.fqdn,
                            "success": False,
                            "error": _(
                                "No matching updates found for specified packages"
                            ),
                        }
                    )
                    continue

                # Create execution log entries
                execution_logs = []
                for update in updates:
                    # Update status to updating
                    update.status = "updating"
                    update.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)

                    # Create execution log
                    execution_log = models.UpdateExecutionLog(
                        host_id=host_id,
                        package_name=update.package_name,
                        package_manager=update.package_manager,
                        from_version=update.current_version,
                        to_version=update.available_version,
                        execution_status="pending",
                        created_at=datetime.now(timezone.utc),
                        updated_at=datetime.now(timezone.utc),
                    )
                    session.add(execution_log)
                    execution_logs.append(execution_log)

                session.commit()

                # Send command to agent via WebSocket
                try:
                    # Build package list with bundle_id for each package
                    packages_to_update = []
                    for update in updates:
                        packages_to_update.append(command_package(update))

                    command_message = create_command_message(
                        "apply_updates",
                        {
                            "packages": packages_to_update,
                        },
                    )

                    queue_ops.enqueue_message(
                        message_type="command",
                        message_data=command_message,
                        direction=QueueDirection.OUTBOUND,
                        host_id=host.id,
                        db=session,
                    )
                    # Commit the session to persist the queued message
                    session.commit()

                    # Audit log the update execution - one message per package per host
                    for update in updates:
                        AuditService.log(
                            db=session,
                            action_type=ActionType.UPDATE,
                            entity_type=EntityType.PACKAGE,
                            description=f"Initiated update of package {update.package_name} from {update.current_version} to {update.available_version} on host {host.fqdn}",
                            result=Result.SUCCESS,
                            user_id=user.id,
                            username=current_user,
                            entity_id=host_id,
                            entity_name=f"{host.fqdn}/{update.package_name}",
                            details={
                                "host_id": host_id,
                                "host_fqdn": host.fqdn,
                                "package_name": update.package_name,
                                "package_manager": update.package_manager,
                                "from_version": update.current_version,
                                "to_version": update.available_version,
                            },
                        )

                    results.append(
                        {
                            "host_id": host_id,
                            "hostname": host.fqdn,
                            "success": True,
                            "message": _("Update execution started"),
                            "packages_count": len(updates),
                        }
                    )

                except (ConnectionError, ValueError, RuntimeError):
                    # Rollback execution status on WebSocket failure
                    logger.exception(
                        "Failed to send the update command to host %s",
                        sanitize_log(host_id),
                    )
                    for log in execution_logs:
                        log.status = "failed"
                        log.error_message = _("Failed to send command")
                    session.commit()

                    results.append(
                        {
                            "host_id": host_id,
                            "hostname": host.fqdn,
                            "success": False,
                            "error": _("Failed to send update command"),
                        }
                    )

            return {"results": results}

    except Exception as e:
        import traceback

        error_details = traceback.format_exc()
        logger.exception("Update execution failed: %s", str(e))
        logger.exception("Full traceback:\n%s", error_details)
        raise HTTPException(
            status_code=500, detail=_("Failed to execute updates")
        ) from e


@router.get("/execution-log/{host_id}")
def get_execution_log(
    host_id: UUID,  # typed: a malformed id is a 422, not a 500 (Lucky 13)
    limit: Optional[int] = Query(50, ge=1, le=1000),
    offset: Optional[int] = Query(0, ge=0, le=2**31 - 1),
    dependencies=Depends(JWTBearer()),
):
    """Get update execution log for a host."""
    try:
        session_factory = request_sessionmaker()
        with session_factory() as session:
            # Verify host exists
            host = session.query(models.Host).filter(models.Host.id == host_id).first()
            if not host:
                raise HTTPException(status_code=404, detail=_("Host not found"))

            # Get execution logs
            logs = (
                session.query(models.UpdateExecutionLog)
                .filter(models.UpdateExecutionLog.host_id == host_id)
                .order_by(desc(models.UpdateExecutionLog.created_at))
                .limit(limit)
                .offset(offset)
                .all()
            )

            log_list = []
            for log in logs:
                log_dict = {
                    "id": str(log.id),
                    "package_name": log.package_name,
                    "package_manager": log.package_manager,
                    "from_version": log.from_version,
                    "to_version": log.to_version,
                    "status": log.status,
                    "started_at": log.started_at,
                    "completed_at": log.completed_at,
                    "success": log.success,
                    "error_message": log.error_message,
                    "created_at": log.created_at,
                }
                log_list.append(log_dict)

            return {
                "host_id": host_id,
                "hostname": host.fqdn,
                "execution_logs": log_list,
            }

    except HTTPException:
        # A deliberate 4xx (bad request, host not found) is the answer, not
        # a failure to wrap into a 500.
        raise
    except Exception as e:
        logger.exception(
            "Failed to get execution log (host_id=%s)", sanitize_log(host_id)
        )
        raise HTTPException(
            status_code=500, detail=_("Failed to get execution log")
        ) from e
