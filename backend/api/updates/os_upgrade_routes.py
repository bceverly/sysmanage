# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""API routes for OS version upgrade management."""

import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_

from backend.api.error_constants import error_internal_server
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.i18n import _
from backend.api.child_host_utils import load_user_on_main
from backend.persistence import models
from backend.persistence.partitions import request_sessionmaker
from backend.security.roles import SecurityRoles
from backend.services import release_upgrade_service
from backend.services.audit_service import ActionType, AuditService, EntityType, Result
from backend.services.release_upgrade_methods import version_from_row
from backend.utils.verbosity_logger import sanitize_log
from backend.websocket.messages import create_command_message
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

queue_ops = QueueOperations()

from .constants import OS_UPGRADE_PACKAGE_MANAGERS
from .models import UpdateExecutionRequest

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/os-upgrades")
def get_os_upgrades(
    host_id: Optional[str] = Query(None), dependencies=Depends(JWTBearer())
):
    """Get available OS version upgrades for all hosts or a specific host."""
    try:
        session_factory = request_sessionmaker()
        with session_factory() as session:
            # Build query for OS upgrades
            query = session.query(models.PackageUpdate).filter(
                models.PackageUpdate.package_manager.in_(OS_UPGRADE_PACKAGE_MANAGERS)
            )

            if host_id:
                # Verify host exists first
                host = (
                    session.query(models.Host).filter(models.Host.id == host_id).first()
                )
                if not host:
                    raise HTTPException(status_code=404, detail=_("Host not found"))
                query = query.filter(models.PackageUpdate.host_id == host_id)

            # Order by host and package manager
            updates = query.order_by(
                models.PackageUpdate.host_id,
                models.PackageUpdate.package_manager,
                models.PackageUpdate.package_name,
            ).all()

            # Format the response with host information
            results = []
            for update in updates:
                host = update.host
                results.append(
                    {
                        "id": str(update.id),
                        "host_id": str(update.host_id),
                        "host_fqdn": host.fqdn,
                        "host_platform": host.platform,
                        "package_name": update.package_name,
                        "current_version": update.current_version,
                        "available_version": update.available_version,
                        "package_manager": update.package_manager,
                        "update_type": update.update_type,
                        "requires_reboot": update.requires_reboot,
                        "size_bytes": update.size_bytes,
                        "discovered_at": (
                            update.discovered_at.isoformat()
                            if update.discovered_at
                            else None
                        ),
                    }
                )

            return {
                "os_upgrades": results,
                "total_count": len(results),
                "hosts_with_upgrades": len({update.host_id for update in updates}),
            }

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error fetching OS upgrades: %s", e)
        raise HTTPException(status_code=500, detail=error_internal_server()) from e


@router.get("/os-upgrades/summary")
def get_os_upgrades_summary(dependencies=Depends(JWTBearer())):
    """Get summary of OS upgrades across all hosts."""
    try:
        session_factory = request_sessionmaker()
        with session_factory() as session:
            # Get OS upgrades by package manager (OS type)
            query = session.query(models.PackageUpdate).filter(
                models.PackageUpdate.package_manager.in_(OS_UPGRADE_PACKAGE_MANAGERS)
            )

            all_upgrades = query.all()

            # Group by package manager (OS type)
            summary_by_os = {}
            for update in all_upgrades:
                os_type = update.package_manager
                if os_type not in summary_by_os:
                    summary_by_os[os_type] = {
                        "package_manager": os_type,
                        "total_hosts": 0,
                        "host_ids": set(),
                        "upgrades": [],
                    }

                summary_by_os[os_type]["host_ids"].add(update.host_id)
                summary_by_os[os_type]["upgrades"].append(
                    {
                        "host_id": update.host_id,
                        "host_fqdn": update.host.fqdn,
                        "package_name": update.package_name,
                        "current_version": update.current_version,
                        "available_version": update.available_version,
                        "update_type": update.update_type,
                    }
                )

            # Convert to final format
            summary = []
            for os_type, data in summary_by_os.items():
                data["total_hosts"] = len(data["host_ids"])
                del data["host_ids"]  # Remove set, not JSON serializable
                summary.append(data)

            # Count total hosts
            total_hosts = (
                session.query(models.Host).filter(models.Host.active.is_(True)).count()
            )

            return {
                "os_upgrades_summary": summary,
                "total_os_upgrades": len(all_upgrades),
                "hosts_with_os_upgrades": len(
                    {update.host_id for update in all_upgrades}
                ),
                "total_hosts": total_hosts,
                "os_upgrades_by_type": {
                    os_type: len(data["upgrades"])
                    for os_type, data in summary_by_os.items()
                },
            }

    except Exception as e:
        logger.exception("Error fetching OS upgrades summary: %s", e)
        raise HTTPException(status_code=500, detail=error_internal_server()) from e


def _start_with_agent_method(session, host, upgrades, user_id) -> Optional[dict]:
    """Start the upgrade through ``os_release_upgrade`` when the host's agent
    reports its method (release_upgrade_service); None for an older agent."""
    if not release_upgrade_service.reports_method(host):
        return None
    target = next(
        (
            version
            for version in (
                version_from_row(update.available_version) for update in upgrades
            )
            if version
        ),
        None,
    )
    try:
        job = release_upgrade_service.start(session, host, target, user_id=user_id)
    except release_upgrade_service.ReleaseUpgradeError as error:
        return {
            "host_id": str(host.id),
            "status": "error",
            "message": _("This host cannot take a release upgrade (%s)") % error.code,
        }
    session.commit()
    return {
        "host_id": str(host.id),
        "status": "success",
        "message": _("OS upgrade command queued for host"),
        "upgrades_count": len(upgrades),
        "requires_reboot": True,
        "job": job,
    }


@router.post("/execute-os-upgrades")
def execute_os_upgrades(  # NOSONAR
    request: UpdateExecutionRequest,
    dependencies=Depends(JWTBearer()),
    current_user: str = Depends(get_current_user),
):
    """
    Execute OS version upgrades on specified hosts.
    This is a specialized version of execute_updates that adds extra safety checks for OS upgrades.
    """
    try:
        # Check if user has permission to apply host OS upgrades
        session_factory = request_sessionmaker()
        with session_factory() as session:
            # Users are server-global: never look one up on a tenant session.
            user = load_user_on_main(current_user)

            if not user.has_role(SecurityRoles.APPLY_HOST_OS_UPGRADE):
                raise HTTPException(
                    status_code=403,
                    detail=_("Permission denied: APPLY_HOST_OS_UPGRADE role required"),
                )

        logger.info(
            "Received OS upgrade execution request: host_ids=%s, package_managers=%s",
            sanitize_log(request.host_ids),
            sanitize_log(request.package_managers),
        )

        # Validate that only OS upgrade package managers are specified
        if request.package_managers:
            invalid_managers = set(request.package_managers) - set(
                OS_UPGRADE_PACKAGE_MANAGERS
            )
            if invalid_managers:
                raise HTTPException(
                    status_code=400,
                    detail=_("Invalid package managers for OS upgrades: {}").format(
                        ", ".join(invalid_managers)
                    ),
                )

        session_factory = request_sessionmaker()
        with session_factory() as session:
            results = []

            # Bulk-fetch active hosts and OS-upgrade PackageUpdates in
            # two queries rather than 2 per host (flagged in the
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
            upgrades_filter = and_(
                models.PackageUpdate.host_id.in_(request.host_ids),
                models.PackageUpdate.package_manager.in_(OS_UPGRADE_PACKAGE_MANAGERS),
            )
            if request.package_managers:
                upgrades_filter = and_(
                    upgrades_filter,
                    models.PackageUpdate.package_manager.in_(request.package_managers),
                )
            if request.package_names:
                upgrades_filter = and_(
                    upgrades_filter,
                    models.PackageUpdate.package_name.in_(request.package_names),
                )
            upgrades_by_host: dict = {}
            for upd in (
                session.query(models.PackageUpdate).filter(upgrades_filter).all()
            ):
                upgrades_by_host.setdefault(str(upd.host_id), []).append(upd)

            for host_id in request.host_ids:
                host = active_hosts_by_id.get(str(host_id))

                if not host:
                    results.append(
                        {
                            "host_id": host_id,
                            "status": "error",
                            "message": _("Host not found or inactive"),
                        }
                    )
                    continue

                # Phase 17.3: image-mode (bootc / rpm-ostree) hosts don't apply
                # package upgrades -- update the atomic OS image instead.
                if getattr(host, "is_image_mode", False):
                    results.append(
                        {
                            "host_id": host_id,
                            "status": "error",
                            "message": _(
                                "This is an image-mode host; update the OS image "
                                "instead of applying package upgrades."
                            ),
                        }
                    )
                    continue

                available_upgrades = upgrades_by_host.get(str(host_id), [])

                if not available_upgrades:
                    results.append(
                        {
                            "host_id": host_id,
                            "status": "no_updates",
                            "message": _("No OS upgrades available for this host"),
                        }
                    )
                    continue

                # 28.16 G24: an agent that reports its release-upgrade
                # method runs os_release_upgrade (the per-OS methods, with a
                # job and its result); older agents keep apply_updates.
                started = _start_with_agent_method(
                    session, host, available_upgrades, user.id
                )
                if started is not None:
                    results.append(started)
                    continue

                # Build the apply_updates command message and enqueue it on
                # the OUTBOUND queue.  The websocket outbound processor is
                # responsible for actually delivering it to the agent -- this
                # endpoint must never call send_message_to_agent directly.
                packages_to_update = [
                    {
                        "package_name": update.package_name,
                        "current_version": update.current_version,
                        "available_version": update.available_version,
                        "package_manager": update.package_manager,
                    }
                    for update in available_upgrades
                ]

                command_message = create_command_message(
                    "apply_updates", {"packages": packages_to_update}
                )

                try:
                    queue_ops.enqueue_message(
                        message_type="command",
                        # create_command_message already returns the dict form
                        # (it calls CommandMessage.to_dict() itself).  Calling
                        # .to_dict() again raised AttributeError, which the
                        # except below swallowed into success=False -- so this
                        # endpoint reported "Failed to queue OS upgrade
                        # command" for every host and never enqueued anything.
                        message_data=command_message,
                        direction=QueueDirection.OUTBOUND,
                        host_id=str(host.id),
                        db=session,
                    )
                    success = True
                except Exception as enqueue_error:
                    logger.exception(
                        "Failed to enqueue OS upgrade command for host %s: %s",
                        host.fqdn,
                        enqueue_error,
                    )
                    success = False

                if success:
                    # Mark updates as in progress
                    for update in available_upgrades:
                        update.updated_at = datetime.now(timezone.utc).replace(
                            tzinfo=None
                        )

                    session.commit()

                    logger.info(
                        "OS upgrade command queued for host %s (%s): %d upgrades",
                        sanitize_log(host_id),
                        host.fqdn,
                        len(available_upgrades),
                    )

                    # Audit log the OS upgrade execution
                    AuditService.log(
                        db=session,
                        action_type=ActionType.UPDATE,
                        entity_type=EntityType.HOST,
                        description=_(
                            "Initiated OS upgrade on host %(fqdn)s with %(upgrade_count)d upgrade(s)"
                        )
                        % {
                            "fqdn": host.fqdn,
                            "upgrade_count": len(available_upgrades),
                        },
                        result=Result.SUCCESS,
                        user_id=user.id,
                        username=current_user,
                        entity_id=host_id,
                        entity_name=host.fqdn,
                        details={
                            "upgrades_count": len(available_upgrades),
                            "package_managers": (
                                request.package_managers
                                if request.package_managers
                                else [u.package_manager for u in available_upgrades]
                            ),
                            "package_names": (
                                request.package_names
                                if request.package_names
                                else [u.package_name for u in available_upgrades]
                            ),
                            "requires_reboot": True,
                        },
                    )

                    results.append(
                        {
                            "host_id": host_id,
                            "status": "success",
                            "message": _("OS upgrade command queued for host"),
                            "upgrades_count": len(available_upgrades),
                            "requires_reboot": True,  # OS upgrades always require reboot
                        }
                    )
                else:
                    results.append(
                        {
                            "host_id": host_id,
                            "status": "error",
                            "message": _("Failed to queue OS upgrade command"),
                        }
                    )

            return {"results": results}

    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error executing OS upgrades: %s", e)
        raise HTTPException(status_code=500, detail=error_internal_server()) from e
