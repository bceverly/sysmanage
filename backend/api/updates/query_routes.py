# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""API routes for querying package updates."""

import logging
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.auth.auth_bearer import JWTBearer
from backend.i18n import _
from backend.persistence import models
from backend.persistence.partitions import request_sessionmaker
from backend.services import agent_activity, update_failures

from .constants import OS_UPGRADE_PACKAGE_MANAGERS
from .models import UpdateStatsSummary
from backend.utils.verbosity_logger import sanitize_log

# An update sent to its host and not yet answered.
UPDATING = "updating"

logger = logging.getLogger(__name__)
router = APIRouter()


def _state(update, busy) -> dict:
    """The row's status, and -- sent to its host and not yet answered -- what
    the host's agent is busy with (the Updates page's "Waiting" pill)."""
    state = {"status": update.status}
    if update.status == UPDATING:
        state["waiting"] = busy.get(str(update.host_id)) or {
            "running": None,
            "reported": False,
        }
    return state


def _busy_hosts(session, rows) -> dict:
    """What each host with an update in flight is busy with."""
    ids = {u.host_id for u, _name in rows if u.status == UPDATING}
    if not ids:
        return {}
    hosts = session.query(models.Host).filter(models.Host.id.in_(ids)).all()
    return agent_activity.waiting_for(hosts)


@router.get("/summary")
def get_update_summary(dependencies=Depends(JWTBearer())):
    """Get summary statistics for package updates across all hosts, including update results."""
    try:
        session_factory = request_sessionmaker()
        with session_factory() as session:
            # Count total hosts
            total_hosts = (
                session.query(models.Host).filter(models.Host.active.is_(True)).count()
            )

            # Package updates only: OS upgrades have their own page and their
            # own count (os_upgrades) and are not in the list these numbers
            # head -- a pending macOS upgrade made the page, and the bell,
            # say 3 updates on 2 hosts over a list of 2 on 1 (2026-12-03).
            packages = session.query(models.PackageUpdate).filter(
                ~models.PackageUpdate.package_manager.in_(OS_UPGRADE_PACKAGE_MANAGERS)
            )

            # Count hosts with updates
            hosts_with_updates = (
                packages.with_entities(models.PackageUpdate.host_id).distinct().count()
            )

            # Count total updates
            total_updates = packages.count()

            # Count security updates (based on update_type)
            security_updates = packages.filter(
                models.PackageUpdate.update_type == "security"
            ).count()

            # Count system updates (based on update_type)
            system_updates = packages.filter(
                models.PackageUpdate.update_type == "system"
            ).count()

            # Count application updates (based on update_type).  OS upgrades
            # are counted on their own below, not here as well (a macOS major
            # upgrade arrives as "enhancement", 2026-12-01).
            application_updates = (
                session.query(models.PackageUpdate)
                .filter(
                    models.PackageUpdate.update_type == "enhancement",
                    ~models.PackageUpdate.package_manager.in_(
                        OS_UPGRADE_PACKAGE_MANAGERS
                    ),
                )
                .count()
            )

            # Count OS upgrades (based on package_manager)
            os_upgrades = (
                session.query(models.PackageUpdate)
                .filter(
                    models.PackageUpdate.package_manager.in_(
                        OS_UPGRADE_PACKAGE_MANAGERS
                    )
                )
                .count()
            )

            # Try to get update results from the update handlers module's cache
            update_results = {}
            try:
                import backend.api.update_handlers as update_handlers_module

                if hasattr(update_handlers_module, "handle_update_apply_result"):
                    handler = getattr(
                        update_handlers_module, "handle_update_apply_result"
                    )
                    if hasattr(handler, "update_results_cache"):
                        update_results = handler.update_results_cache.copy()
            except Exception:  # nosec B110
                pass  # If we can't get the cache, just return empty results

            return {
                "total_hosts": total_hosts,
                "hosts_with_updates": hosts_with_updates,
                "total_updates": total_updates,
                "security_updates": security_updates,
                "system_updates": system_updates,
                "application_updates": application_updates,
                "os_upgrades": os_upgrades,
                "results": update_results,
            }

    except Exception as e:
        logger.exception("Failed to get update summary")
        raise HTTPException(
            status_code=500, detail=_("Failed to get update summary")
        ) from e


@router.get("/{host_id}")
def get_host_updates(
    host_id: UUID,  # typed: a malformed id is a 422, not a 500 (Lucky 13)
    *,
    package_manager: Optional[str] = Query(None),
    security_only: Optional[bool] = Query(None),
    system_only: Optional[bool] = Query(None),
    application_only: Optional[bool] = Query(None),
    dependencies=Depends(JWTBearer()),
):
    """Get package updates for a specific host."""
    try:
        session_factory = request_sessionmaker()
        with session_factory() as session:
            # Verify host exists
            host = session.query(models.Host).filter(models.Host.id == host_id).first()
            if not host:
                raise HTTPException(status_code=404, detail=_("Host not found"))

            # Build query with filters - exclude OS upgrades (they have their own page)
            query = session.query(models.PackageUpdate).filter(
                models.PackageUpdate.host_id == host_id,
                ~models.PackageUpdate.package_manager.in_(OS_UPGRADE_PACKAGE_MANAGERS),
            )

            if package_manager:
                query = query.filter(
                    models.PackageUpdate.package_manager == package_manager
                )

            if security_only:
                query = query.filter(models.PackageUpdate.update_type == "security")

            if system_only:
                query = query.filter(models.PackageUpdate.update_type == "system")

            if application_only:
                query = query.filter(models.PackageUpdate.update_type == "enhancement")

            updates = query.order_by(models.PackageUpdate.package_name).all()

            # Convert to dict format
            update_list = []
            busy = agent_activity.waiting_for([host])
            failures = update_failures.last_failures(
                session, update_failures.keys_of(updates)
            )
            for update in updates:
                update_dict = {
                    "id": str(update.id),
                    "host_id": host_id,  # Add missing host_id
                    "hostname": host.fqdn,  # Add missing hostname
                    **_state(update, busy),
                    "last_failure": update_failures.failure_for(failures, update),
                    "package_name": update.package_name,
                    "current_version": update.current_version,
                    "available_version": update.available_version,
                    "package_manager": update.package_manager,
                    "update_type": update.update_type,
                    # Add frontend-expected boolean fields
                    "is_security_update": update.update_type == "security",
                    "is_system_update": update.update_type == "system",
                    "priority": update.priority,
                    "description": update.description,
                    "requires_reboot": update.requires_reboot,
                    "size_bytes": update.size_bytes,
                    "discovered_at": (
                        update.discovered_at.isoformat()
                        if update.discovered_at
                        else None
                    ),
                    "created_at": (
                        update.created_at.isoformat() if update.created_at else None
                    ),
                    "updated_at": (
                        update.updated_at.isoformat() if update.updated_at else None
                    ),
                }
                update_list.append(update_dict)

            return {
                "host_id": host_id,
                "hostname": host.fqdn,
                "updates": update_list,
                "total_updates": len(update_list),
                "security_updates": len(
                    [u for u in updates if u.update_type == "security"]
                ),
                "system_updates": len(
                    [u for u in updates if u.update_type == "system"]
                ),
                "application_updates": len(
                    [u for u in updates if u.update_type == "enhancement"]
                ),
            }

    except HTTPException:
        # A deliberate 4xx (bad request, host not found) is the answer, not
        # a failure to wrap into a 500.
        raise
    except Exception as e:
        logger.exception(
            "Failed to get host updates (host_id=%s)", sanitize_log(host_id)
        )
        raise HTTPException(
            status_code=500, detail=_("Failed to get host updates")
        ) from e


@router.get("/")
def get_all_updates(  # pylint: disable=too-many-positional-arguments
    security_only: Optional[bool] = Query(None),
    system_only: Optional[bool] = Query(None),
    application_only: Optional[bool] = Query(None),
    package_manager: Optional[str] = Query(None),
    # Bounded: 2**63 overflowed the database driver (Lucky 13 #13).
    limit: Optional[int] = Query(100, ge=1, le=100_000),
    offset: Optional[int] = Query(0, ge=0, le=2**31 - 1),
    dependencies=Depends(JWTBearer()),
):
    """Get package updates across all hosts."""
    try:
        session_factory = request_sessionmaker()
        with session_factory() as session:
            # Build base query - exclude OS upgrades (they have their own page)
            query = (
                session.query(models.PackageUpdate, models.Host.fqdn)
                .join(models.Host)
                .filter(
                    ~models.PackageUpdate.package_manager.in_(
                        OS_UPGRADE_PACKAGE_MANAGERS
                    )
                )
            )

            # Apply filters
            if security_only:
                query = query.filter(models.PackageUpdate.update_type == "security")

            if system_only:
                query = query.filter(models.PackageUpdate.update_type == "system")

            if application_only:
                query = query.filter(models.PackageUpdate.update_type == "enhancement")

            if package_manager:
                query = query.filter(
                    models.PackageUpdate.package_manager == package_manager
                )

            # Get total count before pagination
            total_count = query.count()

            # Apply pagination and ordering
            updates_with_hosts = (
                query.order_by(
                    models.PackageUpdate.update_type,
                    models.Host.fqdn,
                    models.PackageUpdate.package_name,
                )
                .limit(limit)
                .offset(offset)
                .all()
            )

            # Format response
            update_list = []
            busy = _busy_hosts(session, updates_with_hosts)
            failures = update_failures.last_failures(
                session, update_failures.keys_of(u for u, _h in updates_with_hosts)
            )
            for update, hostname in updates_with_hosts:
                update_dict = {
                    "id": str(update.id),
                    "host_id": str(update.host_id),
                    "hostname": hostname,
                    **_state(update, busy),
                    "last_failure": update_failures.failure_for(failures, update),
                    "package_name": update.package_name,
                    "current_version": update.current_version,
                    "available_version": update.available_version,
                    "package_manager": update.package_manager,
                    "update_type": update.update_type,
                    # Add frontend-expected boolean fields
                    "is_security_update": update.update_type == "security",
                    "is_system_update": update.update_type == "system",
                    "priority": update.priority,
                    "description": update.description,
                    "requires_reboot": update.requires_reboot,
                    "size_bytes": update.size_bytes,
                    "discovered_at": (
                        update.discovered_at.isoformat()
                        if update.discovered_at
                        else None
                    ),
                    "created_at": (
                        update.created_at.isoformat() if update.created_at else None
                    ),
                    "updated_at": (
                        update.updated_at.isoformat() if update.updated_at else None
                    ),
                }
                update_list.append(update_dict)

            return {
                "updates": update_list,
                "total_count": total_count,
                "limit": limit,
                "offset": offset,
            }

    except Exception as e:
        logger.exception("Failed to get updates")
        raise HTTPException(status_code=500, detail=_("Failed to get updates")) from e


@router.get("/results", response_model=UpdateStatsSummary)
def get_update_results(dependencies=Depends(JWTBearer())):
    """Get update results."""
    try:
        logger.info("SUCCESS: get_update_results called successfully")
        return UpdateStatsSummary(
            total_hosts=0,
            hosts_with_updates=0,
            total_updates=0,
            security_updates=0,
            system_updates=0,
            application_updates=0,
        )
    except Exception as e:
        logger.exception("Error in get_update_results: %s", e)
        raise HTTPException(
            status_code=500, detail=_("Failed to get update results")
        ) from e


@router.get("/update-status")
def get_update_status(dependencies=Depends(JWTBearer())):
    """Get update status."""
    try:
        import backend.api.agent as agent_module

        if hasattr(agent_module, "handle_update_apply_result"):
            handler = getattr(agent_module, "handle_update_apply_result")
            if hasattr(handler, "update_results_cache"):
                return {"results": handler.update_results_cache.copy()}
        return {"results": {}}
    except Exception as e:
        logger.exception("Error fetching update status: %s", e)
        return {"results": {}, "error": _("Failed to fetch update status")}
