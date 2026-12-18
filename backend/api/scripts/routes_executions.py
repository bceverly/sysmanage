# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
API routes for script execution and execution log management.
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import desc

from backend.api.error_constants import AD_HOC_SCRIPT
from backend.auth.auth_bearer import get_current_user
from backend.i18n import _
from backend.api.child_host_utils import load_user_on_main
from backend.persistence import models
from backend.persistence.partitions import request_sessionmaker
from backend.security.roles import SecurityRoles
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket.messages import CommandType, create_command_message
from backend.websocket.queue_manager import (
    Priority,
    QueueDirection,
    server_queue_manager,
)

from .models import (
    ScriptExecutionLogResponse,
    ScriptExecutionRequest,
    ScriptExecutionResponse,
    ScriptExecutionsResponse,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _require_run_script_user(current_user):
    """Load the user and require the RUN_SCRIPT role."""
    # Check if user has permission to run scripts
    # Users are server-global: never look one up on a tenant session.
    auth_user = load_user_on_main(current_user)

    if not auth_user.has_role(SecurityRoles.RUN_SCRIPT):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: RUN_SCRIPT role required"),
        )
    return auth_user


def _load_runnable_host(db_session, execution_request: ScriptExecutionRequest):
    """Verify host exists, is active, and accepts a one-off script."""
    host = (
        db_session.query(models.Host)
        .filter(models.Host.id == execution_request.host_id)
        .first()
    )

    if not host:
        raise HTTPException(status_code=404, detail=_("Host not found"))

    if not host.active:
        raise HTTPException(status_code=400, detail=_("Host is not active"))

    # The host's agent runs only approved scripts, and a one-off run
    # has no approval: its agent would refuse it anyway.
    if getattr(host, "script_approval_required", False):
        raise HTTPException(
            status_code=400,
            detail=_(
                "This host requires approval for scripts; run it from a "
                "saved script with approval."
            ),
        )
    return host


def _validate_script_source(execution_request: ScriptExecutionRequest) -> None:
    """Require a saved script, or ad-hoc content with a shell type."""
    # The model's validators skip fields left out entirely, so a body
    # naming neither a saved script nor content reached the database
    # and failed there as a 500 (edition route walk, 2026-11-14).
    if execution_request.saved_script_id:
        return
    if not (execution_request.script_content or "").strip():
        raise HTTPException(
            status_code=422,
            detail=_("Either saved_script_id or script_content must be provided"),
        )
    if not execution_request.shell_type:
        raise HTTPException(
            status_code=422,
            detail=_("shell_type is required for ad-hoc scripts"),
        )


def _resolve_script(db_session, execution_request: ScriptExecutionRequest):
    """Return (content, shell_type, name), from the saved script if one is named."""
    script_content = execution_request.script_content
    shell_type = execution_request.shell_type
    script_name = execution_request.script_name

    # If using saved script, fetch its details
    if not execution_request.saved_script_id:
        return script_content, shell_type, script_name

    saved_script = (
        db_session.query(models.SavedScript)
        .filter(models.SavedScript.id == execution_request.saved_script_id)
        .first()
    )

    if not saved_script:
        raise HTTPException(status_code=404, detail=_("Saved script not found"))

    if not saved_script.is_active:
        raise HTTPException(status_code=400, detail=_("Script is not active"))

    # Use saved script's run_as_user if not overridden
    if not execution_request.run_as_user:
        execution_request.run_as_user = saved_script.run_as_user

    return saved_script.content, saved_script.shell_type, saved_script.name


@router.post("/execute", response_model=ScriptExecutionResponse)
def execute_script(
    execution_request: ScriptExecutionRequest,
    current_user=Depends(get_current_user),
):
    """Execute a script on a remote host."""
    session_factory = request_sessionmaker()
    try:
        with session_factory() as db_session:
            auth_user = _require_run_script_user(current_user)
            host = _load_runnable_host(db_session, execution_request)
            _validate_script_source(execution_request)

            # Prepare script execution data
            execution_id = str(uuid.uuid4())
            execution_uuid = str(uuid.uuid4())  # Separate UUID for agent tracking
            script_content, shell_type, script_name = _resolve_script(
                db_session, execution_request
            )

            # Create execution log entry
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            execution_log = models.ScriptExecutionLog(
                host_id=execution_request.host_id,
                saved_script_id=execution_request.saved_script_id,
                script_name=script_name,
                script_content=script_content,
                shell_type=shell_type,
                run_as_user=execution_request.run_as_user,
                requested_by=current_user,
                execution_id=execution_id,
                execution_uuid=execution_uuid,
                status="pending",
                created_at=now,
                updated_at=now,
            )

            db_session.add(execution_log)
            # Don't commit yet - queue the message in the same transaction

            # Queue script execution command for outbound delivery to agent:
            # a full command envelope (message_type "command", command_type
            # "execute_script", the fields under "parameters").  The bare dict
            # this used to queue had no message_type, so the agent dropped
            # it as unknown (ROADMAP 28.2).
            command_data = create_command_message(
                CommandType.EXECUTE_SCRIPT,
                {
                    "execution_id": execution_id,
                    "execution_uuid": execution_uuid,  # tracking UUID
                    "script_content": script_content,
                    "shell_type": shell_type,
                    "run_as_user": execution_request.run_as_user,
                    "script_name": script_name or AD_HOC_SCRIPT,
                },
            )

            # Queue the message for delivery to the agent
            logger.info(
                "Queueing script execution to host %d (%s)",
                host.id,
                host.fqdn,
            )

            try:
                queue_message_id = server_queue_manager.enqueue_message(
                    message_type="command",
                    message_data=command_data,
                    direction=QueueDirection.OUTBOUND,
                    host_id=host.id,
                    priority=Priority.HIGH,
                    correlation_id=execution_id,
                    db=db_session,
                )

                # Now commit both the execution log AND the queued message together
                db_session.commit()

                logger.info(
                    "Script execution %s queued with message ID %s for host %d (%s)",
                    execution_id,
                    queue_message_id,
                    host.id,
                    host.fqdn,
                )

                # Log the script execution to audit log
                AuditService.log(
                    db=db_session,
                    action_type=ActionType.EXECUTE,
                    entity_type=EntityType.SCRIPT,
                    entity_id=str(execution_log.id),
                    entity_name=script_name or AD_HOC_SCRIPT,
                    user_id=auth_user.id,
                    username=current_user,
                    description=_(
                        "Executed script '{script_name}' on host '{host_fqdn}'"
                    ).format(
                        script_name=script_name or AD_HOC_SCRIPT, host_fqdn=host.fqdn
                    ),
                    details={
                        "execution_id": execution_id,
                        "host_id": str(host.id),
                        "host_fqdn": host.fqdn,
                        "saved_script_id": (
                            str(execution_request.saved_script_id)
                            if execution_request.saved_script_id
                            else None
                        ),
                        "shell_type": shell_type,
                        "run_as_user": execution_request.run_as_user,
                    },
                    result=Result.SUCCESS,
                )
            except Exception as e:
                # Update execution log to failed
                execution_log.status = "failed"
                # Shown in the UI: the fixed message, the detail is logged.
                execution_log.error_message = _("Failed to queue script execution")
                execution_log.updated_at = datetime.now(timezone.utc).replace(
                    tzinfo=None
                )
                db_session.commit()

                logger.exception("Failed to queue script execution: %s", e)
                raise HTTPException(
                    status_code=500,
                    detail=_("Failed to queue script execution"),
                ) from e

            logger.info(
                "Script execution %s requested by %s for host %d",
                execution_id,
                sanitize_log(current_user),
                sanitize_log(execution_request.host_id),
            )

            return ScriptExecutionResponse(
                execution_id=execution_id,
                status="pending",
                message=_("Script execution queued for delivery"),
            )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error executing script: %s", e)
        raise HTTPException(
            status_code=500, detail=_("Failed to execute script")
        ) from e


@router.get("/executions/", response_model=ScriptExecutionsResponse)
def get_script_executions(
    current_user=Depends(get_current_user),
    host_id: Optional[str] = Query(None, description="Filter by host ID"),
    status: Optional[str] = Query(None, description="Filter by status"),
    # Bounded: huge values overflowed the database driver (Lucky 13 #13).
    page: int = Query(1, ge=1, le=2**31 - 1, description="Page number (1-based)"),
    limit: int = Query(
        50, ge=1, le=1000, description="Maximum number of results per page"
    ),
):
    """Get script execution logs with pagination."""
    session_factory = request_sessionmaker()
    try:
        with session_factory() as db_session:
            # Build base query
            base_query = db_session.query(models.ScriptExecutionLog).join(
                models.Host, models.ScriptExecutionLog.host_id == models.Host.id
            )

            if host_id:
                base_query = base_query.filter(
                    models.ScriptExecutionLog.host_id == host_id
                )

            if status:
                base_query = base_query.filter(
                    models.ScriptExecutionLog.status == status
                )

            # Get total count
            total = base_query.count()

            # Calculate offset and pages
            offset = (page - 1) * limit
            pages = (total + limit - 1) // limit if total > 0 else 1

            # Get paginated results
            query = base_query.order_by(desc(models.ScriptExecutionLog.created_at))
            query = query.offset(offset).limit(limit)

            executions = query.all()

            # Add host FQDN to response and ensure UUID conversion
            execution_results = []
            for execution in executions:
                execution_results.append(
                    ScriptExecutionLogResponse(
                        id=str(execution.id),
                        host_id=str(execution.host_id),
                        host_fqdn=execution.host.fqdn,
                        saved_script_id=(
                            str(execution.saved_script_id)
                            if execution.saved_script_id
                            else None
                        ),
                        script_name=execution.script_name,
                        shell_type=execution.shell_type,
                        run_as_user=execution.run_as_user,
                        requested_by=execution.requested_by,
                        execution_id=execution.execution_id,
                        status=execution.status,
                        started_at=execution.started_at,
                        completed_at=execution.completed_at,
                        exit_code=execution.exit_code,
                        stdout_output=execution.stdout_output,
                        stderr_output=execution.stderr_output,
                        error_message=execution.error_message,
                        created_at=execution.created_at,
                        updated_at=execution.updated_at,
                    )
                )

            return ScriptExecutionsResponse(
                executions=execution_results, total=total, page=page, pages=pages
            )

    except Exception as e:
        logger.exception("Error fetching script executions: %s", e)
        raise HTTPException(
            status_code=500, detail=_("Failed to fetch script executions")
        ) from e


@router.delete("/executions/{execution_id}")
def delete_script_execution(
    execution_id: str,
    current_user=Depends(get_current_user),
):
    """Delete a specific script execution by execution ID."""
    session_factory = request_sessionmaker()
    try:
        with session_factory() as db_session:
            # Check if user has permission to delete script executions
            # Users are server-global: never look one up on a tenant session.
            auth_user = load_user_on_main(current_user)

            if not auth_user.has_role(SecurityRoles.DELETE_SCRIPT_EXECUTION):
                raise HTTPException(
                    status_code=403,
                    detail=_(
                        "Permission denied: DELETE_SCRIPT_EXECUTION role required"
                    ),
                )

            execution = (
                db_session.query(models.ScriptExecutionLog)
                .filter(models.ScriptExecutionLog.execution_id == execution_id)
                .first()
            )

            if not execution:
                raise HTTPException(
                    status_code=404, detail=_("Script execution not found")
                )

            script_name = execution.script_name
            execution_log_id = str(execution.id)

            db_session.delete(execution)
            db_session.commit()

            # Log the deletion to audit log
            AuditService.log_delete(
                db=db_session,
                entity_type=EntityType.SCRIPT,
                entity_id=execution_log_id,
                entity_name=f"execution of '{script_name}'",
                user_id=auth_user.id,
                username=current_user,
                details={
                    "execution_id": execution_id,
                    "script_name": script_name,
                },
            )

            logger.info(
                "Deleted script execution %s by user %s",
                sanitize_log(execution_id),
                sanitize_log(current_user),
            )
            return {"message": _("Script execution deleted successfully")}
    except HTTPException:
        raise
    except Exception as e:
        db_session.rollback()
        logger.exception(
            "Error deleting script execution %s: %s", sanitize_log(execution_id), e
        )
        raise HTTPException(
            status_code=500, detail=_("Failed to delete script execution")
        ) from e


@router.delete("/executions/bulk")
def delete_script_executions_bulk(
    execution_ids: List[str] = Body(...),
    current_user=Depends(get_current_user),
):
    """Delete multiple script executions by execution IDs."""
    session_factory = request_sessionmaker()
    try:
        with session_factory() as db_session:
            # Check if user has permission to delete script executions
            # Users are server-global: never look one up on a tenant session.
            auth_user = load_user_on_main(current_user)

            if not auth_user.has_role(SecurityRoles.DELETE_SCRIPT_EXECUTION):
                raise HTTPException(
                    status_code=403,
                    detail=_(
                        "Permission denied: DELETE_SCRIPT_EXECUTION role required"
                    ),
                )

            # Get execution info before deleting for audit log
            executions_to_delete = (
                db_session.query(models.ScriptExecutionLog)
                .filter(models.ScriptExecutionLog.execution_id.in_(execution_ids))
                .all()
            )

            deleted_count = len(executions_to_delete)

            # Delete the executions
            db_session.query(models.ScriptExecutionLog).filter(
                models.ScriptExecutionLog.execution_id.in_(execution_ids)
            ).delete(synchronize_session=False)

            db_session.commit()

            # Log the bulk deletion to audit log
            AuditService.log_delete(
                db=db_session,
                entity_type=EntityType.SCRIPT,
                entity_name=f"{deleted_count} script execution(s)",
                user_id=auth_user.id,
                username=current_user,
                details={
                    "execution_ids": execution_ids,
                    "deleted_count": deleted_count,
                    "script_names": [e.script_name for e in executions_to_delete],
                },
            )

            logger.info(
                "Bulk deleted %d script executions by user %s",
                deleted_count,
                sanitize_log(current_user),
            )
            return {
                "message": _("Script executions deleted successfully"),
                "deleted_count": deleted_count,
            }
    except Exception as e:
        db_session.rollback()
        logger.exception("Error bulk deleting script executions: %s", e)
        raise HTTPException(
            status_code=500, detail=_("Failed to delete script executions")
        ) from e


@router.get("/executions/{execution_id}", response_model=ScriptExecutionLogResponse)
def get_script_execution(
    execution_id: str,
    current_user=Depends(get_current_user),
):
    """Get a specific script execution by execution ID."""
    session_factory = request_sessionmaker()
    try:
        with session_factory() as db_session:
            execution = (
                db_session.query(models.ScriptExecutionLog)
                .join(models.Host, models.ScriptExecutionLog.host_id == models.Host.id)
                .filter(models.ScriptExecutionLog.execution_id == execution_id)
                .first()
            )

            if not execution:
                raise HTTPException(
                    status_code=404, detail=_("Script execution not found")
                )

            return ScriptExecutionLogResponse(
                id=str(execution.id),
                host_id=str(execution.host_id),
                host_fqdn=execution.host.fqdn,
                saved_script_id=(
                    str(execution.saved_script_id)
                    if execution.saved_script_id
                    else None
                ),
                script_name=execution.script_name,
                shell_type=execution.shell_type,
                run_as_user=execution.run_as_user,
                requested_by=execution.requested_by,
                execution_id=execution.execution_id,
                status=execution.status,
                started_at=execution.started_at,
                completed_at=execution.completed_at,
                exit_code=execution.exit_code,
                stdout_output=execution.stdout_output,
                stderr_output=execution.stderr_output,
                error_message=execution.error_message,
                created_at=execution.created_at,
                updated_at=execution.updated_at,
            )

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(
            "Error fetching script execution %s: %s", sanitize_log(execution_id), e
        )
        raise HTTPException(
            status_code=500, detail=_("Failed to fetch script execution")
        ) from e
