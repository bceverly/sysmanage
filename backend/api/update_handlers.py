# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Update result handlers for SysManage agent communication.
Handles update application results and status tracking.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import and_, update
from sqlalchemy.orm import Session

from backend.i18n import _
from backend.persistence.models import Host, PackageUpdate, UpdateExecutionLog
from backend.services import auto_update_results, disk_space, update_failures

# Use standard logger that respects /etc/sysmanage.yaml configuration
logger = logging.getLogger(__name__)

# Cache for storing update results
update_results_cache = {}


def _latest_pending_logs(db: Session, host_id, all_pkgs) -> dict:
    """The most recent pending UpdateExecutionLog per package.

    Keyed (name, manager) -> log row, with the most recent first per key.
    """
    pkg_keys = [
        (p.get("package_name"), p.get("package_manager"))
        for p in all_pkgs
        if p.get("package_name") and p.get("package_manager")
    ]
    latest_pending_log_by_pkg: dict = {}
    if not pkg_keys:
        return latest_pending_log_by_pkg
    from sqlalchemy import tuple_  # local import -- keep callers tidy

    for log in (
        db.query(UpdateExecutionLog)
        .filter(
            UpdateExecutionLog.host_id == host_id,
            tuple_(
                UpdateExecutionLog.package_name,
                UpdateExecutionLog.package_manager,
            ).in_(pkg_keys),
            UpdateExecutionLog.execution_status == "pending",
        )
        .order_by(UpdateExecutionLog.created_at.desc())
        .all()
    ):
        key = (log.package_name, log.package_manager)
        # Keep only the first (most recent) per key.
        latest_pending_log_by_pkg.setdefault(key, log)
    return latest_pending_log_by_pkg


def _record_updated_package(
    db: Session, host_id, package: dict, latest_pending_log_by_pkg: dict
) -> None:
    """A package the agent updated: drop its pending update, log success."""
    package_name = package.get("package_name")
    package_manager = package.get("package_manager")
    if not (package_name and package_manager):
        return

    # Delete the package_update entry since it was successfully applied
    result = (
        db.query(PackageUpdate)
        .filter(
            and_(
                PackageUpdate.host_id == host_id,
                PackageUpdate.package_name == package_name,
                PackageUpdate.package_manager == package_manager,
            )
        )
        .delete()
    )

    logger.info(
        "Removed successfully updated package %s from pending updates (rows affected: %d)",
        package_name,
        result,
    )

    # Update execution log to success
    exec_result = latest_pending_log_by_pkg.get((package_name, package_manager))

    if exec_result:
        exec_result.execution_status = "success"
        exec_result.completed_at = datetime.now(timezone.utc)
        exec_result.updated_at = datetime.now(timezone.utc)
        logger.info("Updated execution log for %s to success", package_name)


def _record_failed_package(
    db: Session, host_id, package: dict, latest_pending_log_by_pkg: dict
) -> None:
    """A package the agent could not update: mark it and its log failed."""
    package_name = package.get("package_name")
    package_manager = package.get("package_manager")
    error = update_failures.reason_of(package) or "Unknown error"
    if not (package_name and package_manager):
        return

    # Update the package status to failed
    stmt = (
        update(PackageUpdate)
        .where(
            and_(
                PackageUpdate.host_id == host_id,
                PackageUpdate.package_name == package_name,
                PackageUpdate.package_manager == package_manager,
            )
        )
        .values(
            status="failed",
            updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )
    result = db.execute(stmt)
    logger.info(
        "Updated package %s status to failed (rows affected: %d)",
        package_name,
        result.rowcount,
    )

    # Update execution log to failed
    exec_result = latest_pending_log_by_pkg.get((package_name, package_manager))

    if exec_result:
        exec_result.execution_status = "failed"
        exec_result.completed_at = datetime.now(timezone.utc)
        exec_result.updated_at = datetime.now(timezone.utc)
        exec_result.error_log = error
        logger.info("Updated execution log for %s to failed", package_name)
    else:
        # No request of this server's to close (an automatic or fleet run):
        # the reason is kept all the same, for the host's updates to show.
        update_failures.record_without_request(db, host_id, package)


def _mark_reboot_required(db: Session, host_id) -> None:
    """Flag the host as needing a reboot."""
    db.execute(
        update(Host)
        .where(Host.id == host_id)
        .values(
            reboot_required=True,
            reboot_required_updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )


async def handle_update_apply_result(  # NOSONAR
    db: Session, connection, message_data: dict
):
    """Handle update application result message from agent."""
    # Import validation helper
    from backend.utils.host_validation import validate_host_id

    # Check for host_id in message data (agent-provided)
    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": _("Host not registered"),
            "data": {},
        }

    if not hasattr(connection, "host_id") or not connection.host_id:
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": _("Host not registered"),
            "data": {},
        }

    try:
        hostname = message_data.get("hostname", "unknown")
        updated_packages = message_data.get("updated_packages", [])
        failed_packages = message_data.get("failed_packages", [])
        requires_reboot = message_data.get("requires_reboot", False)

        logger.info(
            "Update application result from %s: %d succeeded, %d failed",
            hostname,
            len(updated_packages),
            len(failed_packages),
        )

        # Cache the results for the frontend to access
        update_results_cache[str(connection.host_id)] = {
            "updated_packages": updated_packages,
            "failed_packages": failed_packages,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        # Bulk-fetch the most-recent pending UpdateExecutionLog for
        # every (package_name, package_manager) we touch, instead of
        # one ``.first()`` per package (flagged in the Phase 6 N+1
        # audit).
        latest_pending_log_by_pkg = _latest_pending_logs(
            db, connection.host_id, updated_packages + failed_packages
        )

        # Update package statuses in database
        for package in updated_packages:
            _record_updated_package(
                db, connection.host_id, package, latest_pending_log_by_pkg
            )

        for package in failed_packages:
            _record_failed_package(
                db, connection.host_id, package, latest_pending_log_by_pkg
            )

        # Refused for want of room: the host shows why, with the agent's own
        # floor (ROADMAP 28.16: t480 refused updates with no warning shown).
        disk_space.record_refusal(db, connection.host_id, failed_packages)

        # The host needs a reboot when the agent says so for the whole run
        # (macOS, the BSDs) or for any package it applied (fwupd).  The
        # column is ``reboot_required``: this wrote ``requires_reboot``,
        # which does not exist, so every result that needed a reboot was
        # rolled back whole and its packages stayed "updating" (production,
        # nextcloud, 2026-11-02: "Unconsumed column names: requires_reboot").
        requires_reboot = bool(requires_reboot) or any(
            p.get("requires_reboot") for p in updated_packages
        )
        if requires_reboot:
            _mark_reboot_required(db, connection.host_id)

        # 26.1: close the automatic runs these results finished.
        auto_update_results.note_results(
            db,
            connection.host_id,
            {log.run_id for log in latest_pending_log_by_pkg.values()},
            requires_reboot,
            datetime.now(timezone.utc).replace(tzinfo=None),
        )

        db.commit()

        logger.info(
            "Update results processed successfully for host %s", connection.host_id
        )

        return {
            "message_type": "success",
            "updated_count": len(updated_packages),
            "failed_count": len(failed_packages),
            "requires_reboot": requires_reboot,
        }

    except Exception as e:
        logger.exception("Error processing update results: %s", e)
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "update_result_failed",
            "message": _("Failed to process update results"),
            "data": {},
        }


# Make the cache available to other modules
handle_update_apply_result.update_results_cache = update_results_cache
