# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""API routes for executing package updates."""

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, desc

from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.api.child_host_utils import load_user_on_main
from backend.persistence import models
from backend.persistence.partitions import request_sessionmaker
from backend.security.roles import SecurityRoles
from backend.services import fleet_four_eyes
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


@dataclass
class _UpdateRun:
    """Per-request state shared by every host in one execute call."""

    session: Any
    user: Any
    current_user: str


def _require_update_user(session_factory, current_user: str):
    """Load the user and require the APPLY_SOFTWARE_UPDATE role."""
    # Check if user has permission to apply software updates
    with session_factory() as _session:
        # Users are server-global: never look one up on a tenant session.
        user = load_user_on_main(current_user)

        if not user.has_role(SecurityRoles.APPLY_SOFTWARE_UPDATE):
            raise HTTPException(
                status_code=403,
                detail=_("Permission denied: APPLY_SOFTWARE_UPDATE role required"),
            )
    return user


def _fetch_hosts_and_updates(session, request: UpdateExecutionRequest):
    """Bulk-fetch active hosts and their pending PackageUpdates.

    Two queries rather than 2 per host (flagged in the Phase 6 N+1
    audit).  Dicts are keyed by str(id) so they match the request
    payload's UUID strings.
    """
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
    return active_hosts_by_id, updates_by_host


def _update_precheck(host_id, host, updates) -> Optional[dict]:
    """Return a result dict when the host cannot take the updates, else None."""
    if not host:
        return {
            "host_id": host_id,
            "success": False,
            "error": _("Host not found or inactive"),
        }

    # Phase 17.3: image-mode (bootc / rpm-ostree) hosts don't apply
    # package updates -- the OS is an atomic image. Stage/apply the
    # image instead (Image Mode tab). Skip rather than dispatch.
    if getattr(host, "is_image_mode", False):
        return {
            "host_id": host_id,
            "hostname": host.fqdn,
            "success": False,
            "error": _(
                "This is an image-mode host; update the OS image "
                "instead of applying package updates."
            ),
        }

    if not updates:
        return {
            "host_id": host_id,
            "hostname": host.fqdn,
            "success": False,
            "error": _("No matching updates found for specified packages"),
        }
    return None


def _create_execution_logs(session, host_id, updates) -> list:
    """Mark the updates as updating and add a pending execution log for each."""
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
    return execution_logs


def _audit_update_execution(run: _UpdateRun, host_id, host, updates) -> None:
    """Audit log the update execution - one message per package per host."""
    for update in updates:
        AuditService.log(
            db=run.session,
            action_type=ActionType.UPDATE,
            entity_type=EntityType.PACKAGE,
            description=f"Initiated update of package {update.package_name} from {update.current_version} to {update.available_version} on host {host.fqdn}",
            result=Result.SUCCESS,
            user_id=run.user.id,
            username=run.current_user,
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


def _send_updates_to_host(run: _UpdateRun, host_id, host, updates) -> dict:
    """Queue the apply_updates command for one host and return its result."""
    session = run.session
    # Create execution log entries
    execution_logs = _create_execution_logs(session, host_id, updates)

    # Send command to agent via WebSocket
    try:
        # Build package list with bundle_id for each package
        packages_to_update = [command_package(update) for update in updates]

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

        _audit_update_execution(run, host_id, host, updates)

        return {
            "host_id": host_id,
            "hostname": host.fqdn,
            "success": True,
            "message": _("Update execution started"),
            "packages_count": len(updates),
        }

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

        return {
            "host_id": host_id,
            "hostname": host.fqdn,
            "success": False,
            "error": _("Failed to send update command"),
        }


def _execute_updates_for_host(run: _UpdateRun, host_id, host, updates) -> dict:
    """Run the update execution for one requested host."""
    precheck = _update_precheck(host_id, host, updates)
    if precheck is not None:
        return precheck
    return _send_updates_to_host(run, host_id, host, updates)


def _package_summary(request: UpdateExecutionRequest) -> str:
    """The packages a request updates, for the approvals card."""
    names = list(request.package_names)
    for target in request.targets or []:
        names.extend(target.package_names)
    names = list(dict.fromkeys(names))
    text = ", ".join(names[:10])
    return text + (", ..." if len(names) > 10 else "")


def _run_updates(session, user, request: UpdateExecutionRequest) -> dict:
    """Send the updates ``request`` names, as ``user``."""
    run = _UpdateRun(session, user, user.userid)
    results = []
    for group in request.groups():
        active_hosts_by_id, updates_by_host = _fetch_hosts_and_updates(session, group)
        results.extend(
            _execute_updates_for_host(
                run,
                host_id,
                active_hosts_by_id.get(str(host_id)),
                updates_by_host.get(str(host_id), []),
            )
            for host_id in group.host_ids
        )
    return {"results": results}


def _perform_approved(db, user, request: dict) -> dict:
    """Four-eyes approved a held update run: exactly the stored request."""
    return _run_updates(db, user, UpdateExecutionRequest(**request))


fleet_four_eyes.register(
    fleet_four_eyes.UPDATE_RUN,
    role=SecurityRoles.APPLY_SOFTWARE_UPDATE,
    denied=lambda: _("Permission denied: APPLY_SOFTWARE_UPDATE role required"),
    perform=_perform_approved,
)


@router.post("/execute")
def execute_updates(
    request: UpdateExecutionRequest,
    dependencies=Depends(JWTBearer()),
    current_user: str = Depends(get_current_user),
):
    """Execute package updates on specified hosts.  A request aimed at
    more hosts than the tenant's four-eyes threshold waits for a second
    approver (28.5)."""
    try:
        session_factory = request_sessionmaker()
        user = _require_update_user(session_factory, current_user)

        logger.info(
            "Received update execution request: host_ids=%s, package_names=%s, package_managers=%s",
            sanitize_log(request.all_host_ids()),
            sanitize_log(request.package_names),
            sanitize_log(request.package_managers),
        )
        if not request.names_a_host():
            raise HTTPException(status_code=422, detail=_("host_ids cannot be empty"))
        if request.host_ids and not request.package_names:
            raise HTTPException(
                status_code=422, detail=_("package_names cannot be empty")
            )
        with session_factory() as session:
            held = fleet_four_eyes.hold(
                session,
                user,
                kind=fleet_four_eyes.UPDATE_RUN,
                host_ids=request.all_host_ids(),
                request=request.model_dump(exclude_defaults=True),
                name=_package_summary(request),
            )
            if held is not None:
                return held
            return _run_updates(session, user, request)

    except HTTPException:
        # A deliberate 4xx (missing role) is the answer, not a failure to
        # wrap into a 500.
        raise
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
                    # The model's columns (this read status, success and
                    # error_message, which it has not: every host with a log
                    # answered 500).
                    "status": log.execution_status,
                    "started_at": log.started_at,
                    "completed_at": log.completed_at,
                    "success": log.execution_status == "success",
                    "error_message": log.error_log,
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
