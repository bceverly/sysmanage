# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
This module houses the API routes for antivirus status management in SysManage.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, validator
from sqlalchemy.orm import Session, sessionmaker

from backend.api.error_constants import (
    error_host_not_found,
    error_invalid_host_id,
    error_permission_denied,
)
from backend.auth.auth_bearer import JWTBearer, require_authenticated_user
from backend.i18n import _
from backend.persistence import db as persistence_db
from backend.persistence import models
from backend.persistence.partitions import get_tenant_db
from backend.security.roles import SecurityRoles
from backend.services import av_auto_deploy, av_plan_builder, av_swap
from backend.services import fleet_four_eyes
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket.messages import CommandType, Message, MessageType


def _host_info_for_av_planner(host: models.Host) -> dict:
    """Pack a Host's OS fields into the dict the AV plan builder expects."""
    return av_auto_deploy.host_info_for_planner(host)


from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

logger = logging.getLogger(__name__)

router = APIRouter()
queue_ops = QueueOperations()


class AntivirusStatusResponse(BaseModel):
    """Response model for antivirus status."""

    id: str
    host_id: str
    software_name: Optional[str] = None
    install_path: Optional[str] = None
    version: Optional[str] = None
    enabled: Optional[bool] = None
    last_updated: datetime

    @validator("id", "host_id", pre=True)
    def convert_uuid_to_string(cls, value):  # pylint: disable=no-self-argument
        """Convert UUID objects to strings."""
        if isinstance(value, uuid.UUID):
            return str(value)
        return value

    @validator("last_updated", pre=True)
    def add_utc_timezone(cls, value):  # pylint: disable=no-self-argument
        """Add UTC timezone to naive datetime."""
        if isinstance(value, datetime) and value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    class Config:
        from_attributes = True
        json_encoders = {datetime: lambda v: v.isoformat() if v else None}


@router.get(
    "/hosts/{host_id}/antivirus-status",
    response_model=Optional[AntivirusStatusResponse],
)
def get_antivirus_status(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    dependencies=Depends(JWTBearer()),
):
    """Get antivirus status for a specific host."""
    try:
        # Convert host_id to UUID
        try:
            host_uuid = uuid.UUID(host_id)
        except ValueError as e:
            raise HTTPException(
                status_code=400,
                detail=error_invalid_host_id(),
            ) from e

        # Check if host exists
        host = db.query(models.Host).filter(models.Host.id == host_uuid).first()
        if not host:
            raise HTTPException(
                status_code=404,
                detail=error_host_not_found(),
            )

        # Get antivirus status
        status = (
            db.query(models.AntivirusStatus)
            .filter(models.AntivirusStatus.host_id == host_uuid)
            .first()
        )

        if not status:
            return None

        return status

    except HTTPException:
        raise
    except Exception as e:
        logger.exception(
            "Error getting antivirus status for host %s: %s", sanitize_log(host_id), e
        )
        raise HTTPException(
            status_code=500,
            detail=_("Failed to retrieve antivirus status"),
        ) from e


class AntivirusDeployRequest(BaseModel):
    """Request model for deploying antivirus to hosts."""

    host_ids: List[str]
    # Deploy even to hosts below the package's memory floor
    # (av_auto_deploy.MIN_MEMORY_MB) -- e.g. a host with swap the server
    # cannot see.
    allow_low_memory: bool = False


class AntivirusDeployResponse(BaseModel):
    """Response model for antivirus deployment."""

    success_count: int
    failed_hosts: List[dict]
    message: str


@dataclass
class _AvDeployRun:
    """State shared by every host in one deploy_antivirus request."""

    session: Any
    audit_session: Any
    current_user: Any
    deploy_request: AntivirusDeployRequest
    hosts_by_id: dict
    defaults_by_os: dict
    invalid_ids: list


def _av_failure(host_id_str: str, hostname: str, reason: str) -> dict:
    """One failed_hosts entry."""
    return {"host_id": host_id_str, "hostname": hostname, "reason": reason}


def _split_host_ids(host_ids: List[str]):
    """Split request host ids into parsed UUIDs and the ids that do not parse."""
    valid_uuids = []
    invalid_ids = []
    for hid in host_ids:
        try:
            valid_uuids.append(uuid.UUID(hid))
        except ValueError:
            invalid_ids.append(hid)
    return valid_uuids, invalid_ids


def _deploy_after_swap(run: _AvDeployRun, host, host_id, host_id_str, package):
    """Ask a low-memory host for swap first; failure entry or None when queued."""
    swap = _swap_first(run.session, host, package)
    if swap is None:
        return _av_failure(host_id_str, host.fqdn, _low_memory_reason(host, package))
    # Swap first; the deploy follows the moment it is made.
    AuditService.log(
        db=run.audit_session, user_id=run.current_user.id,
        username=run.current_user.userid, action_type=ActionType.EXECUTE,
        entity_type=EntityType.HOST, entity_id=str(host_id),
        entity_name=host.fqdn,
        description=f"Requested antivirus deployment for host {host.fqdn} "
        f"after adding {swap} MB of swap",
        result=Result.SUCCESS,
        details={"antivirus_package": package, "swap_mb": swap},
    )  # fmt: skip
    return None


def _queue_av_deploy(run: _AvDeployRun, host, host_id, host_id_str, package) -> None:
    """Queue the deploy plan for one host and audit it."""
    session = run.session
    # Build a declarative deploy plan; agent runs it via
    # apply_deployment_plan.
    deploy_plan = av_plan_builder.build_deploy_plan(
        _host_info_for_av_planner(host),
        package,
    )
    command_message = Message(
        message_type=MessageType.COMMAND,
        data={
            "command_type": CommandType.APPLY_DEPLOYMENT_PLAN,
            "parameters": {"plan": deploy_plan},
        },
    )

    # Send command to agent via WebSocket/queue
    queue_ops.enqueue_message(
        message_type="command",
        message_data=command_message.to_dict(),
        direction=QueueDirection.OUTBOUND,
        host_id=str(host_id),
        db=session,
    )
    # An operator deployed it: automatic management may resume.
    av_auto_deploy.operator_opt_in(session, host_id)

    # Audit log the antivirus deployment (main engine)
    AuditService.log(
        db=run.audit_session,
        user_id=run.current_user.id,
        username=run.current_user.userid,
        action_type=ActionType.EXECUTE,
        entity_type=EntityType.HOST,
        entity_id=str(host_id),
        entity_name=host.fqdn,
        description=f"Requested antivirus deployment for host {host.fqdn}",
        result=Result.SUCCESS,
        details={"antivirus_package": package},
    )

    logger.info(
        "Antivirus deployment initiated for host %s (%s) with package %s",
        host.fqdn,
        sanitize_log(host_id_str),
        package,
    )


def _deploy_to_host(run: _AvDeployRun, host_id_str: str) -> Optional[dict]:
    """Deploy antivirus to one host: a failed_hosts entry, or None on success."""
    if host_id_str in run.invalid_ids:
        return _av_failure(host_id_str, "Unknown", _("Invalid host ID format"))

    host_id = uuid.UUID(host_id_str)
    host = run.hosts_by_id.get(host_id)
    if not host:
        return _av_failure(host_id_str, "Unknown", _("Host not found"))

    # The shared OS resolver's name: "Ubuntu", "RHEL", "OpenBSD".
    os_name = av_auto_deploy.os_name_for_defaults(host)
    if not os_name:
        return _av_failure(
            host_id_str, host.fqdn, _("Unable to determine host operating system")
        )

    # Lookup antivirus default in the prefetched dict (built
    # in deploy_antivirus): most specific name first,
    # then the family's, then the platform's (28.16 G4).
    antivirus_default = av_auto_deploy.default_package(host, run.defaults_by_os)

    if not antivirus_default or not antivirus_default.antivirus_package:
        return _av_failure(
            host_id_str,
            host.fqdn,
            _("No antivirus default configured for OS: %s") % os_name,
        )

    package = antivirus_default.antivirus_package
    # A resident scanner on a host too small for it takes the
    # whole machine down; the operator must ask for it explicitly.
    shortfall = av_auto_deploy.memory_shortfall(host, package)
    if shortfall and not run.deploy_request.allow_low_memory:
        return _deploy_after_swap(run, host, host_id, host_id_str, package)

    _queue_av_deploy(run, host, host_id, host_id_str, package)
    return None


def _deploy_message(success_count: int, total_count: int) -> str:
    """The response message for a deploy request."""
    if success_count == total_count:
        return _("Antivirus deployment initiated for all %d hosts") % success_count
    if success_count > 0:
        return _(
            "Antivirus deployment initiated for %(success_count)d of %(total_count)d hosts"
        ) % {
            "success_count": success_count,
            "total_count": total_count,
        }
    return _("Antivirus deployment failed for all hosts")


@router.post(
    "/deploy",
    # More hosts than the four-eyes threshold answer that the deployment
    # waits for a second approver (28.5).
    response_model=Union[AntivirusDeployResponse, Dict[str, Any]],
)
def deploy_antivirus(
    deploy_request: AntivirusDeployRequest,
    db_session: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Deploy antivirus to one or more hosts."""
    # Authorization is resolved on the MAIN engine by
    # require_authenticated_user (user/role data is server-global); host and
    # antivirus-default data route to the tenant engine via ``db_session``.
    if not current_user.has_role(SecurityRoles.DEPLOY_ANTIVIRUS):
        raise HTTPException(
            status_code=403,
            detail=_("Permission denied: DEPLOY_ANTIVIRUS role required"),
        )
    held = fleet_four_eyes.hold(
        db_session,
        current_user,
        kind=fleet_four_eyes.ANTIVIRUS,
        host_ids=deploy_request.host_ids,
        request=deploy_request.model_dump(),
        name=None,
    )
    if held is not None:
        return held
    session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=persistence_db.get_engine()
    )

    # Process each host
    success_count = 0
    failed_hosts = []

    # Host and antivirus-default data live in the tenant database (``session``
    # below = ``db_session``); the audit trail stays on the main engine
    # (``audit_session``).
    with session_local() as audit_session:
        session = db_session
        # Bulk-fetch all hosts and all AntivirusDefaults upfront in two
        # queries instead of 2 per host (flagged in the Phase 6 N+1
        # audit).  AntivirusDefault is a tiny lookup table -- load all
        # rows; many hosts share an OS so per-host lookups duplicate
        # work.
        valid_uuids, invalid_ids = _split_host_ids(deploy_request.host_ids)
        hosts_by_id = {
            h.id: h
            for h in (
                session.query(models.Host).filter(models.Host.id.in_(valid_uuids)).all()
                if valid_uuids
                else []
            )
        }
        defaults_by_os = {
            d.os_name: d for d in session.query(models.AntivirusDefault).all()
        }
        run = _AvDeployRun(
            session=session,
            audit_session=audit_session,
            current_user=current_user,
            deploy_request=deploy_request,
            hosts_by_id=hosts_by_id,
            defaults_by_os=defaults_by_os,
            invalid_ids=invalid_ids,
        )

        for host_id_str in deploy_request.host_ids:
            try:
                failure = _deploy_to_host(run, host_id_str)
            except Exception as e:
                logger.exception(
                    "Error deploying antivirus to host %s: %s",
                    sanitize_log(host_id_str),
                    e,
                )
                failure = _av_failure(
                    host_id_str,
                    "Unknown",
                    _("Failed to queue the antivirus deployment"),
                )
            if failure:
                failed_hosts.append(failure)
            else:
                success_count += 1

        # Commit the session to persist all queued messages
        session.commit()

    # Generate response message
    message = _deploy_message(success_count, len(deploy_request.host_ids))

    return AntivirusDeployResponse(
        success_count=success_count, failed_hosts=failed_hosts, message=message
    )


fleet_four_eyes.register(
    fleet_four_eyes.ANTIVIRUS,
    role=SecurityRoles.DEPLOY_ANTIVIRUS,
    denied=lambda: _("Permission denied: DEPLOY_ANTIVIRUS role required"),
    perform=lambda db, user, request: deploy_antivirus(
        AntivirusDeployRequest(**request), db_session=db, current_user=user
    ).model_dump(),
)


def _swap_first(session, host, package) -> Optional[int]:
    """With "Add swap to hosts with too little memory for ClamAV" on, ask the host for
    the swap it lacks (av_swap): the MB asked for, or None when it cannot."""
    if not av_swap.enabled():
        return None
    size = av_swap.swap_needed_mb(host, av_auto_deploy.MIN_MEMORY_MB.get(package))
    if av_swap.cannot_add(host, size):
        return None
    av_swap.queue(
        session, host, package, size, datetime.now(timezone.utc).replace(tzinfo=None)
    )
    return size


def _low_memory_reason(host, package) -> str:
    floor = av_auto_deploy.MIN_MEMORY_MB[package]
    reason = _(
        "%(package)s needs at least %(needed)d MB of memory and swap; this host "
        "has %(total)d MB of memory and %(swap)d MB of swap"
    ) % {"package": package, "needed": floor,
         "total": getattr(host, "memory_total_mb", None) or 0,
         "swap": getattr(host, "swap_total_mb", None) or 0}  # fmt: skip
    if not av_swap.enabled():
        return (
            reason
            + ". "
            + _(
                "Turn on Add swap to hosts with too little memory for ClamAV under "
                "Settings, Antivirus, or add memory."
            )
        )
    why = av_swap.cannot_add(host, av_swap.swap_needed_mb(host, floor))
    return reason + (". " + _("Swap cannot be added: %s") % why if why else "")


@router.post(
    "/hosts/{host_id}/antivirus/enable",
    dependencies=[Depends(JWTBearer())],
)
def enable_antivirus(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Enable antivirus on a specific host."""
    # Authorization is resolved on the MAIN engine by
    # require_authenticated_user; host/queue data routes to the tenant engine
    # via ``db``, and the audit trail stays on the main engine.
    if not current_user.has_role(SecurityRoles.ENABLE_ANTIVIRUS):
        raise HTTPException(status_code=403, detail=error_permission_denied())
    audit_session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=persistence_db.get_engine()
    )

    # Get host
    host = db.query(models.Host).filter(models.Host.id == host_id).first()
    if not host:
        raise HTTPException(status_code=404, detail=error_host_not_found())

    plan = av_plan_builder.build_enable_plan(_host_info_for_av_planner(host))
    message = Message(
        message_type=MessageType.COMMAND,
        data={
            "command_type": CommandType.APPLY_DEPLOYMENT_PLAN,
            "parameters": {"plan": plan},
            "timeout": 300,
        },
    )

    queue_ops.enqueue_message(
        message_type="command",
        message_data=message.to_dict(),
        direction=QueueDirection.OUTBOUND,
        host_id=str(host.id),
        db=db,
    )

    # An operator enabled it: automatic management may resume.
    av_auto_deploy.operator_opt_in(db, host.id)

    # Commit the tenant session to persist the queued message.
    db.commit()

    # Audit log the antivirus enable command (main engine).
    with audit_session_local() as audit_session:
        AuditService.log(
            db=audit_session,
            user_id=current_user.id,
            username=current_user.userid,
            action_type=ActionType.EXECUTE,
            entity_type=EntityType.HOST,
            entity_id=str(host.id),
            entity_name=host.fqdn,
            description=f"Requested antivirus enable for host {host.fqdn}",
            result=Result.SUCCESS,
        )
        audit_session.commit()

    logger.info("Antivirus enable command sent to host %s", host.fqdn)
    return {
        "message": _("Antivirus enable command sent successfully"),
    }


@router.post(
    "/hosts/{host_id}/antivirus/disable",
    dependencies=[Depends(JWTBearer())],
)
def disable_antivirus(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Disable antivirus on a specific host."""
    # Authorization is resolved on the MAIN engine by
    # require_authenticated_user; host/queue data routes to the tenant engine
    # via ``db``, and the audit trail stays on the main engine.
    if not current_user.has_role(SecurityRoles.DISABLE_ANTIVIRUS):
        raise HTTPException(status_code=403, detail=error_permission_denied())
    audit_session_local = sessionmaker(
        autocommit=False, autoflush=False, bind=persistence_db.get_engine()
    )

    # Get host
    host = db.query(models.Host).filter(models.Host.id == host_id).first()
    if not host:
        raise HTTPException(status_code=404, detail=error_host_not_found())

    plan = av_plan_builder.build_disable_plan(_host_info_for_av_planner(host))
    message = Message(
        message_type=MessageType.COMMAND,
        data={
            "command_type": CommandType.APPLY_DEPLOYMENT_PLAN,
            "parameters": {"plan": plan},
            "timeout": 300,
        },
    )

    queue_ops.enqueue_message(
        message_type="command",
        message_data=message.to_dict(),
        direction=QueueDirection.OUTBOUND,
        host_id=str(host.id),
        db=db,
    )

    # Disabled on purpose: automatic deploy must not turn it back on.
    av_auto_deploy.operator_opt_out(db, host.id, "disabled", current_user.userid)

    # Commit the tenant session to persist the queued message.
    db.commit()

    # Audit log the antivirus disable command (main engine).
    with audit_session_local() as audit_session:
        AuditService.log(
            db=audit_session,
            user_id=current_user.id,
            username=current_user.userid,
            action_type=ActionType.EXECUTE,
            entity_type=EntityType.HOST,
            entity_id=str(host.id),
            entity_name=host.fqdn,
            description=f"Requested antivirus disable for host {host.fqdn}",
            result=Result.SUCCESS,
        )
        audit_session.commit()

    logger.info("Antivirus disable command sent to host %s", host.fqdn)
    return {"message": _("Antivirus disable command sent successfully")}


@router.post(
    "/hosts/{host_id}/antivirus/remove",
    dependencies=[Depends(JWTBearer())],
)
def remove_antivirus(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Remove antivirus from a specific host."""
    try:
        # Authorization is resolved on the MAIN engine by
        # require_authenticated_user; host/queue data routes to the tenant
        # engine via ``db``, and the audit trail stays on the main engine.
        logger.info(
            "remove_antivirus called for host_id=%s by user=%s",
            sanitize_log(host_id),
            sanitize_log(current_user.userid),
        )
        if not current_user.has_role(SecurityRoles.REMOVE_ANTIVIRUS):
            logger.error(
                "User %s lacks REMOVE_ANTIVIRUS role",
                sanitize_log(current_user.userid),
            )
            raise HTTPException(status_code=403, detail=error_permission_denied())
        audit_session_local = sessionmaker(
            autocommit=False, autoflush=False, bind=persistence_db.get_engine()
        )

        # Get host
        host = db.query(models.Host).filter(models.Host.id == host_id).first()
        if not host:
            logger.error("Host not found: %s", sanitize_log(host_id))
            raise HTTPException(status_code=404, detail=error_host_not_found())

        plan = av_plan_builder.build_remove_plan(_host_info_for_av_planner(host))
        message = Message(
            message_type=MessageType.COMMAND,
            data={
                "command_type": CommandType.APPLY_DEPLOYMENT_PLAN,
                "parameters": {"plan": plan},
                "timeout": 300,
            },
        )

        queue_ops.enqueue_message(
            message_type="command",
            message_data=message.to_dict(),
            direction=QueueDirection.OUTBOUND,
            host_id=str(host.id),
            db=db,
        )

        # Removed on purpose: automatic deploy must not reinstall it.
        av_auto_deploy.operator_opt_out(db, host.id, "removed", current_user.userid)

        # Commit the tenant session to persist the queued message.
        db.commit()

        # Audit log the antivirus remove command (main engine).
        with audit_session_local() as audit_session:
            AuditService.log(
                db=audit_session,
                user_id=current_user.id,
                username=current_user.userid,
                action_type=ActionType.EXECUTE,
                entity_type=EntityType.HOST,
                entity_id=str(host.id),
                entity_name=host.fqdn,
                description=f"Requested antivirus removal for host {host.fqdn}",
                result=Result.SUCCESS,
            )
            audit_session.commit()

        logger.info("Antivirus remove command sent to host %s", host.fqdn)
        return {"message": _("Antivirus remove command sent successfully")}
    except HTTPException:
        raise
    except Exception as e:
        # The cause stays in the server log; the browser gets a fixed message.
        logger.exception("Unexpected error in remove_antivirus")
        raise HTTPException(
            status_code=500, detail=_("Failed to send the antivirus remove command")
        ) from e


class AntivirusCoverageResponse(BaseModel):
    """Response model for antivirus coverage statistics."""

    total_hosts: int
    hosts_with_antivirus: int
    hosts_without_antivirus: int
    coverage_percentage: float


@router.get(
    "/antivirus-coverage",
    response_model=AntivirusCoverageResponse,
    dependencies=[Depends(JWTBearer())],
)
def get_antivirus_coverage(db: Session = Depends(get_tenant_db)):
    """Get antivirus coverage statistics across all registered hosts."""
    try:
        total_hosts = db.query(models.Host).count()

        if total_hosts == 0:
            return AntivirusCoverageResponse(
                total_hosts=0,
                hosts_with_antivirus=0,
                hosts_without_antivirus=0,
                coverage_percentage=0.0,
            )

        # Bulk-fetch instead of one query per host (the previous loop
        # issued 2N queries -- flagged in the Phase 6 audit).  Two
        # queries total now, regardless of fleet size.
        opensource_host_ids = {
            row[0]
            for row in db.query(models.AntivirusStatus.host_id)
            .filter(models.AntivirusStatus.enabled.is_(True))
            .all()
        }
        commercial_host_ids = {
            row[0]
            for row in db.query(models.CommercialAntivirusStatus.host_id)
            .filter(models.CommercialAntivirusStatus.antivirus_enabled.is_(True))
            .all()
        }
        hosts_with_antivirus = len(opensource_host_ids | commercial_host_ids)
        hosts_without_antivirus = total_hosts - hosts_with_antivirus
        coverage_percentage = (
            (hosts_with_antivirus / total_hosts * 100) if total_hosts > 0 else 0.0
        )

        return AntivirusCoverageResponse(
            total_hosts=total_hosts,
            hosts_with_antivirus=hosts_with_antivirus,
            hosts_without_antivirus=hosts_without_antivirus,
            coverage_percentage=round(coverage_percentage, 2),
        )

    except Exception as e:
        logger.exception("Error getting antivirus coverage statistics: %s", e)
        raise HTTPException(
            status_code=500,
            detail=_("Failed to retrieve antivirus coverage"),
        ) from e


def _swap_record(db: Session, host_id: str):
    return (
        db.query(models.AntivirusAutoDeploy)
        .filter(models.AntivirusAutoDeploy.host_id == host_id)
        .first()
    )


@router.get("/hosts/{host_id}/antivirus/swap", dependencies=[Depends(JWTBearer())])
def antivirus_swap(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """The swap SysManage added so this host clears ClamAV's memory floor
    (av_swap); the card offers to remove it once antivirus is gone."""
    record = _swap_record(db, host_id)
    return {"swap_added_mb": record.swap_added_mb if record else None}


@router.post(
    "/hosts/{host_id}/antivirus/remove-swap", dependencies=[Depends(JWTBearer())]
)
def remove_antivirus_swap(
    host_id: str,
    db: Session = Depends(get_tenant_db),
    current_user=Depends(require_authenticated_user),
):
    """Remove the swap file SysManage added for ClamAV."""
    if not current_user.has_role(SecurityRoles.REMOVE_ANTIVIRUS):
        raise HTTPException(status_code=403, detail=error_permission_denied())
    host = db.query(models.Host).filter(models.Host.id == host_id).first()
    if not host:
        raise HTTPException(status_code=404, detail=error_host_not_found())
    record = _swap_record(db, host_id)
    if record is None or not record.swap_added_mb:
        raise HTTPException(
            status_code=409, detail=_("SysManage has not added swap to this host")
        )
    av_swap.queue_removal(db, host)
    size = record.swap_added_mb
    record.swap_added_mb = None
    db.commit()
    audit = sessionmaker(
        autocommit=False, autoflush=False, bind=persistence_db.get_engine()
    )
    with audit() as session:
        AuditService.log(
            db=session, user_id=current_user.id, username=current_user.userid,
            action_type=ActionType.EXECUTE, entity_type=EntityType.HOST,
            entity_id=str(host.id), entity_name=host.fqdn,
            description=f"Requested removal of the {size} MB swap file SysManage "
            f"added to {host.fqdn}",
            result=Result.SUCCESS,
        )  # fmt: skip
        session.commit()
    return {"message": _("Swap removal sent")}
