# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Software and Package data handlers for SysManage agent communication.
Handles software inventory, package updates, available packages, third-party repositories, and antivirus status.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import and_, delete, or_, update
from sqlalchemy.orm import Session

from backend.api.error_constants import error_host_not_registered
from backend.api.handlers.inventory_diff import replace_host_rows
from backend.i18n import _
from backend.services import package_update_first_seen as first_seen
from backend.services import windows_definition_updates
from backend.services.syspatch_classification import classify_syspatch_updates
from backend.persistence.models import (
    AntivirusStatus,
    AvailablePackage,
    FirewallStatus,
    GraylogAttachment,
    Host,
    InstallationPackage,
    InstallationRequest,
    PackageUpdate,
    SoftwarePackage,
    ThirdPartyRepository,
)

# Moved to its own module (2026-12-02, several products per host); kept
# importable from here for callers that name this module.
from backend.api.handlers.commercial_antivirus_handlers import (  # noqa: E402,F401  pylint: disable=unused-import
    handle_commercial_antivirus_status_update,
)

# Logger for debugging - use existing root logger configuration
debug_logger = logging.getLogger("debug_logger")


SOFTWARE_COLUMNS = ("package_name", "package_version", "package_manager",
                    "package_description", "architecture", "install_path",
                    "channel", "revision", "confinement", "source_package",
                    "source_version")  # fmt: skip


def _software_row(package: dict) -> dict:
    return {
        "package_name": package.get("package_name"),
        "package_version": package.get("version") or "unknown",
        "package_manager": package.get("package_manager", "unknown"),
        "package_description": package.get("description"),
        "architecture": package.get("architecture"),
        "install_path": package.get("installation_path"),
        "channel": package.get("channel"),
        "revision": package.get("revision"),
        "confinement": package.get("confinement"),
        "source_package": package.get("source_package"),
        "source_version": package.get("source_version"),
    }


async def handle_software_update(db: Session, connection, message_data: dict):
    """Handle software inventory update message from agent."""
    from backend.utils.host_validation import validate_host_id

    # Check for host_id in message data (agent-provided)
    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    if not hasattr(connection, "host_id") or not connection.host_id:
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    try:
        # Handle software packages
        software_packages = message_data.get("software_packages", [])
        changed = False
        if software_packages:
            # Phase 22.2: write only the rows that changed (inventory_diff).
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            inserted, deleted = replace_host_rows(
                db,
                SoftwarePackage,
                connection.host_id,
                (_software_row(package) for package in software_packages),
                SOFTWARE_COLUMNS,
                {"created_at": now, "updated_at": now},
            )
            changed = bool(inserted or deleted)

        # When the host last reported; and, only when rows were added or
        # removed, when its software last changed.  The vulnerability scan
        # tick rescans on the second: an unchanged hourly report must not
        # rescan the host (2026-12-21, prod CPU).
        reported = datetime.now(timezone.utc)
        values = {"software_updated_at": reported}
        if changed:
            values["software_changed_at"] = reported
        db.execute(update(Host).where(Host.id == connection.host_id).values(**values))

        db.commit()

        debug_logger.info(
            "Software inventory updated for host %s: %d packages",
            connection.host_id,
            len(software_packages),
        )

        return {
            "message_type": "success",
            "result": _("software_inventory_updated"),
        }

    except Exception as e:
        debug_logger.exception("Error updating software inventory: %s", e)
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to update software inventory"),
            "data": {},
        }


def _dedupe_package_updates(available_updates):
    """Deduplicate updates based on (package_name, package_manager).

    Keeps the last occurrence of each unique package.
    """
    seen_packages = {}
    for package_update in available_updates:
        key = (
            package_update.get("package_name"),
            package_update.get("package_manager"),
        )
        seen_packages[key] = package_update

    # Convert back to list for processing
    return list(seen_packages.values())


def _package_update_type(package_update: dict) -> str:
    """Determine update type based on agent flags."""
    # Map agent data to database model fields
    is_security = package_update.get("is_security_update", False)
    is_system = package_update.get("is_system_update", False)
    if is_security:
        return "security"
    if is_system:
        return "system"
    return "enhancement"


def _add_package_update(db: Session, host_id, package_update: dict, seen) -> None:
    """Add one reported package update row, skipping one with no new version."""
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    debug_logger.info("Package update keys: %s", list(package_update.keys()))

    # Handle case where new_version is None - skip if no version available
    new_version = package_update.get("new_version") or package_update.get(
        "available_version"
    )
    debug_logger.info(
        "Package %s: new_version=%s, available_version=%s, resolved=%s",
        package_update.get("package_name", "unknown"),
        package_update.get("new_version"),
        package_update.get("available_version"),
        new_version,
    )

    if not new_version:
        debug_logger.warning(
            "Skipping package update %s - no new version available",
            package_update.get("package_name", "unknown"),
        )
        return

    update_type = _package_update_type(package_update)

    # What the manager installs by: winget bundle / WU update / fwupd device
    bundle_id = next(
        (package_update.get(k) for k in ("bundle_id", "update_id", "device_id")
         if package_update.get(k)), None)  # fmt: skip

    package_update_record = PackageUpdate(
        host_id=host_id,
        package_name=package_update.get("package_name"),
        bundle_id=bundle_id,  # Actual package ID for package managers (bundle_id for winget, update_id for Windows Update)
        current_version=package_update.get("current_version") or "unknown",
        available_version=new_version,  # Use validated version
        package_manager=package_update.get("package_manager", "unknown"),
        update_type=update_type,
        size_bytes=package_update.get("update_size"),
        requires_reboot=bool(package_update.get("requires_reboot")),
        held=bool(package_update.get("held")),  # pinned (26.1)
        # Required timestamp fields
        discovered_at=first_seen.keep(seen, package_update, new_version, now),
        created_at=now,
        updated_at=now,
    )
    try:
        db.add(package_update_record)
        debug_logger.info(
            "Added package update: %s %s -> %s (%s)",
            package_update.get("package_name"),
            package_update.get("current_version"),
            new_version,
            update_type,
        )
    except Exception as e:
        debug_logger.exception(
            "Failed to add package update %s: %s",
            package_update.get("package_name", "unknown"),
            str(e),
        )


async def handle_package_updates_update(  # NOSONAR
    db: Session, connection, message_data: dict
):
    """Handle package updates information from agent."""
    from backend.utils.host_validation import validate_host_id

    # Check for host_id in message data (agent-provided)
    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    if not hasattr(connection, "host_id") or not connection.host_id:
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    try:
        seen = first_seen.first_seen(db, connection.host_id)  # 26.3, before the delete
        db.execute(
            delete(PackageUpdate).where(PackageUpdate.host_id == connection.host_id)
        )
        # Flush to ensure DELETE completes before INSERT operations
        db.flush()

        # Process available updates
        available_updates = message_data.get("available_updates", [])
        total_updates = len(available_updates)

        debug_logger.info(
            "Processing %d package updates for host %s",
            total_updates,
            connection.host_id,
        )

        # Debug: log first package update structure to understand data format
        if available_updates:
            debug_logger.info(
                "Sample package update structure: %s", available_updates[0]
            )

        # Defender's signature updates are not pending updates (2026-12-20):
        # an older agent still sends them; dropping them here clears them.
        available_updates = windows_definition_updates.without_definition_updates(
            available_updates if isinstance(available_updates, list) else []
        )

        # Deduplicate updates based on (package_name, package_manager)
        available_updates = _dedupe_package_updates(available_updates)
        debug_logger.info(
            "After deduplication: %d unique package updates",
            len(available_updates),
        )

        classify_syspatch_updates(db, connection.host_id, available_updates)
        for package_update in available_updates:
            _add_package_update(db, connection.host_id, package_update, seen)

        # updates_updated_at always (a report replayed from the queue is still
        # a report -- it is what tells "nothing pending" from "never checked");
        # last_access only for a live connection, not queued old messages.
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        values = {"updates_updated_at": now}
        if not getattr(connection, "is_mock_connection", False):
            values["last_access"] = now
        db.execute(update(Host).where(Host.id == connection.host_id).values(**values))

        db.commit()

        debug_logger.info(
            "Package updates stored successfully for host %s: %d updates",
            connection.host_id,
            total_updates,
        )

        return {
            "message_type": "success",
            "updates_processed": total_updates,
        }

    except Exception as e:
        debug_logger.exception("Error storing package updates: %s", e)
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to store updates"),
            "data": {},
        }


def _collection_scope(db: Session, connection, os_name, os_version):
    """``(host_id, None)`` for a package collection the reporting host may
    store, else ``(None, error_response)``."""
    from backend.api.package_host_selector import (  # noqa: PLC0415
        host_matches_os,
    )

    host_id = getattr(connection, "host_id", None)
    host = db.query(Host).filter(Host.id == host_id).first() if host_id else None
    if host is None:
        return None, {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }
    if host_matches_os(host, os_name, os_version):
        return str(host_id), None
    error_msg = _(
        "Host %(host_fqdn)s (%(host_platform)s %(host_platform_release)s) "
        "attempted to report packages for %(os_name)s %(os_version)s"
    ) % {
        "host_fqdn": host.fqdn,
        "host_platform": host.platform,
        "host_platform_release": host.platform_release,
        "os_name": os_name,
        "os_version": os_version,
    }
    debug_logger.error(error_msg)
    return None, {
        "message_type": "error",
        "error_type": "os_mismatch",
        "message": error_msg,
        "data": {},
    }


def handle_package_collection(db: Session, connection, message_data: dict):
    """Handle package collection result from agent."""
    debug_logger.info(
        "Processing package collection result from %s",
        getattr(connection, "hostname", "unknown"),
    )

    try:
        # Extract package data from the message
        packages = message_data.get("packages", {})
        os_name = message_data.get("os_name", "Unknown")
        os_version = message_data.get("os_version", "Unknown")
        hostname = message_data.get("hostname")
        total_packages = message_data.get("total_packages", 0)

        debug_logger.info(
            "Package collection data: OS=%s %s, hostname=%s, total_packages=%d, package_managers=%s",
            os_name,
            os_version,
            hostname,
            total_packages,
            list(packages.keys()) if packages else "none",
        )

        if not packages:
            debug_logger.warning("No package data received in command result")
            return {
                "message_type": "package_collection_result_ack",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "status": "no_data",
            }

        # 28.5: the reporting host's OWN catalog rows only (as the batch path
        # does), and only for the OS it runs -- deleting by (os_name,
        # os_version) let one host wipe and replace every host's catalog.
        host_id, refusal = _collection_scope(db, connection, os_name, os_version)
        if refusal is not None:
            return refusal
        debug_logger.info("Clearing existing packages for %s %s", os_name, os_version)
        db.execute(
            delete(AvailablePackage).where(
                AvailablePackage.package_manager.in_(list(packages.keys())),
                or_(
                    AvailablePackage.host_id == host_id,
                    and_(
                        AvailablePackage.host_id.is_(None),
                        AvailablePackage.os_name == os_name,
                        AvailablePackage.os_version == os_version,
                    ),
                ),
            )
        )

        # Process each package manager's packages
        total_inserted = 0
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        for package_manager, package_list in packages.items():
            debug_logger.info(
                "Processing %d packages from %s", len(package_list), package_manager
            )

            batch_packages = []
            for package in package_list:
                available_package = AvailablePackage(
                    host_id=host_id,
                    os_name=os_name,
                    os_version=os_version,
                    package_manager=package_manager,
                    package_name=package.get("name", ""),
                    package_version=package.get("version", ""),
                    package_description=package.get("description", ""),
                    last_updated=now,
                    created_at=now,
                )
                batch_packages.append(available_package)

                # Insert in batches to avoid memory issues
                if len(batch_packages) >= 1000:
                    db.add_all(batch_packages)
                    db.flush()
                    total_inserted += len(batch_packages)
                    batch_packages = []

            # Insert remaining packages
            if batch_packages:
                db.add_all(batch_packages)
                db.flush()
                total_inserted += len(batch_packages)

            debug_logger.info(
                "Completed processing %s packages, total inserted so far: %d",
                package_manager,
                total_inserted,
            )

        # Commit all changes
        db.commit()

        debug_logger.info(
            "Successfully stored %d packages for %s %s",
            total_inserted,
            os_name,
            os_version,
        )

        return {
            "message_type": "package_collection_result_ack",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "processed",
            "packages_stored": total_inserted,
        }

    except Exception as e:
        debug_logger.exception(
            "Error processing package collection result from %s: %s",
            getattr(connection, "hostname", "unknown"),
            e,
        )
        db.rollback()

        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to process package collection result"),
            "data": {},
        }


async def handle_third_party_repository_update(
    db: Session, connection, message_data: dict
):
    """Handle third-party repository update message from agent."""
    from backend.utils.host_validation import validate_host_id

    # Check for host_id in message data (agent-provided)
    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    if not hasattr(connection, "host_id") or not connection.host_id:
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    try:
        # Handle third-party repositories
        repositories = message_data.get("repositories", [])

        debug_logger.info(
            "Processing third-party repository update from %s with %d repositories",
            getattr(connection, "hostname", "unknown"),
            len(repositories),
        )

        # Delete existing repositories for this host
        db.execute(
            delete(ThirdPartyRepository).where(
                ThirdPartyRepository.host_id == connection.host_id
            )
        )

        # Add new repositories
        repos_added = 0
        for repo in repositories:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            repository = ThirdPartyRepository(
                host_id=connection.host_id,
                name=repo.get("name", ""),
                type=repo.get("type", "unknown"),
                url=repo.get("url"),
                enabled=repo.get("enabled", True),
                file_path=repo.get("file_path"),
                last_updated=now,
            )
            db.add(repository)
            repos_added += 1

        # Update host timestamp
        host = db.query(Host).filter(Host.id == connection.host_id).first()
        if host:
            # We don't have a specific timestamp field for third-party repos yet,
            # but we can use last_access or add one in the future
            pass

        db.commit()

        debug_logger.info(
            "Successfully stored %d third-party repositories for host %s",
            repos_added,
            getattr(connection, "hostname", "unknown"),
        )

        return {
            "message_type": "third_party_repository_update_ack",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "processed",
            "repositories_stored": repos_added,
        }

    except Exception as e:
        debug_logger.exception(
            "Error processing third-party repository update from %s: %s",
            getattr(connection, "hostname", "unknown"),
            e,
        )
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to process third-party repository update"),
            "data": {},
        }


async def handle_antivirus_status_update(db: Session, connection, message_data: dict):
    """Handle antivirus status update message from agent."""
    from backend.utils.host_validation import validate_host_id

    # Check for host_id in message data (agent-provided)
    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    if not hasattr(connection, "host_id") or not connection.host_id:
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    try:
        # Extract antivirus status information
        software_name = message_data.get("software_name")
        install_path = message_data.get("install_path")
        version = message_data.get("version")
        enabled = message_data.get("enabled")

        debug_logger.info(
            "Processing antivirus status update from %s: software=%s, enabled=%s",
            getattr(connection, "hostname", "unknown"),
            software_name,
            enabled,
        )

        # Delete existing antivirus status for this host (if any)
        db.execute(
            delete(AntivirusStatus).where(AntivirusStatus.host_id == connection.host_id)
        )

        # Add new antivirus status (only if software is detected)
        if software_name:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            antivirus_status = AntivirusStatus(
                host_id=connection.host_id,
                software_name=software_name,
                install_path=install_path,
                version=version,
                enabled=enabled,
                last_updated=now,
            )
            db.add(antivirus_status)

        db.commit()

        debug_logger.info(
            "Successfully stored antivirus status for host %s",
            getattr(connection, "hostname", "unknown"),
        )

        return {
            "message_type": "antivirus_status_update_ack",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "processed",
        }

    except Exception as e:
        debug_logger.exception(
            "Error processing antivirus status update from %s: %s",
            getattr(connection, "hostname", "unknown"),
            e,
        )
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to process antivirus status update"),
            "data": {},
        }


async def handle_firewall_status_update(db: Session, connection, message_data: dict):
    """Handle firewall status update message from agent."""
    from backend.utils.host_validation import validate_host_id

    # Check for host_id in message data (agent-provided)
    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    if not hasattr(connection, "host_id") or not connection.host_id:
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    try:
        # Extract firewall status information
        firewall_name = message_data.get("firewall_name")
        enabled = message_data.get("enabled", False)
        tcp_open_ports = message_data.get(
            "tcp_open_ports"
        )  # JSON string or list (legacy)
        udp_open_ports = message_data.get(
            "udp_open_ports"
        )  # JSON string or list (legacy)
        ipv4_ports = message_data.get("ipv4_ports")  # JSON string or list
        ipv6_ports = message_data.get("ipv6_ports")  # JSON string or list

        debug_logger.info(
            "Processing firewall status update from %s: firewall=%s, enabled=%s",
            getattr(connection, "hostname", "unknown"),
            firewall_name,
            enabled,
        )

        # Delete existing firewall status for this host (if any)
        db.execute(
            delete(FirewallStatus).where(FirewallStatus.host_id == connection.host_id)
        )

        # Add new firewall status
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        # Convert lists to JSON strings if needed
        import json

        if isinstance(tcp_open_ports, list):
            tcp_open_ports = json.dumps(tcp_open_ports)
        if isinstance(udp_open_ports, list):
            udp_open_ports = json.dumps(udp_open_ports)
        if isinstance(ipv4_ports, list):
            ipv4_ports = json.dumps(ipv4_ports)
        if isinstance(ipv6_ports, list):
            ipv6_ports = json.dumps(ipv6_ports)

        firewall_status = FirewallStatus(
            host_id=connection.host_id,
            firewall_name=firewall_name,
            enabled=enabled,
            tcp_open_ports=tcp_open_ports,
            udp_open_ports=udp_open_ports,
            ipv4_ports=ipv4_ports,
            ipv6_ports=ipv6_ports,
            last_updated=now,
        )
        db.add(firewall_status)
        db.commit()

        debug_logger.info(
            "Successfully stored firewall status for host %s",
            getattr(connection, "hostname", "unknown"),
        )

        return {
            "message_type": "firewall_status_update_ack",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "processed",
        }

    except Exception as e:
        debug_logger.exception(
            "Error processing firewall status update from %s: %s",
            getattr(connection, "hostname", "unknown"),
            e,
        )
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to process firewall status update"),
            "data": {},
        }


async def handle_graylog_status_update(db: Session, connection, message_data: dict):
    """Handle Graylog attachment status update message from agent."""
    from backend.utils.host_validation import validate_host_id

    # Check for host_id in message data (agent-provided)
    agent_host_id = message_data.get("host_id")
    if agent_host_id and not await validate_host_id(db, connection, agent_host_id):
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    if not hasattr(connection, "host_id") or not connection.host_id:
        return {
            "message_type": "error",
            "error_type": "host_not_registered",
            "message": error_host_not_registered(),
            "data": {},
        }

    try:
        # Extract Graylog status information
        is_attached = message_data.get("is_attached", False)
        target_hostname = message_data.get("target_hostname")
        target_ip = message_data.get("target_ip")
        mechanism = message_data.get("mechanism")
        port = message_data.get("port")

        debug_logger.info(
            "Processing Graylog status update from %s: is_attached=%s, mechanism=%s",
            getattr(connection, "hostname", "unknown"),
            is_attached,
            mechanism,
        )

        # Delete existing Graylog status for this host (if any)
        db.execute(
            delete(GraylogAttachment).where(
                GraylogAttachment.host_id == connection.host_id
            )
        )

        # Add new Graylog status
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        graylog_attachment = GraylogAttachment(
            host_id=connection.host_id,
            is_attached=is_attached,
            target_hostname=target_hostname,
            target_ip=target_ip,
            mechanism=mechanism,
            port=port,
            detected_at=now,
            updated_at=now,
        )
        db.add(graylog_attachment)
        db.commit()

        debug_logger.info(
            "Successfully stored Graylog attachment status for host %s",
            getattr(connection, "hostname", "unknown"),
        )

        return {
            "message_type": "graylog_status_update_ack",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "status": "processed",
        }

    except Exception as e:
        debug_logger.exception(
            "Error processing Graylog status update from %s: %s",
            getattr(connection, "hostname", "unknown"),
            e,
        )
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to process Graylog status update"),
            "data": {},
        }


async def handle_installation_complete(  # NOSONAR  # awaited by router
    db: Session, connection, message_data: dict
):
    """Handle ``installation_complete`` message from agent.

    The agent sends this once a server-initiated package install/uninstall
    finishes (replaces the legacy ``POST /agent/installation-complete``
    HTTP path so the report flows through the standard inbound queue).
    Updates the matching ``InstallationRequest`` + per-package status.

    NOSONAR: ``async def`` is required because the inbound message router
    awaits every handler uniformly; the body is currently sync I/O against
    a SQLAlchemy ``Session``.  Same pattern as ``handle_package_updates_update``
    a few hundred lines above.
    """
    request_id = message_data.get("request_id")
    success = bool(message_data.get("success"))
    result_log = message_data.get("result_log") or ""

    if not request_id:
        debug_logger.error(
            "installation_complete from %s missing request_id",
            getattr(connection, "hostname", "unknown"),
        )
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Missing request_id in installation_complete"),
            "data": {},
        }

    try:
        # 28.5: only a request made of THIS host; another host's is "not found".
        installation_request = (
            db.query(InstallationRequest)
            .filter(
                InstallationRequest.id == request_id,
                InstallationRequest.host_id == getattr(connection, "host_id", None),
            )
            .first()
        )
        if not installation_request:
            debug_logger.warning(
                "installation_complete: request %s not found for host %s",
                request_id,
                getattr(connection, "host_id", None),
            )
            return {
                "message_type": "error",
                "error_type": "not_found",
                "message": _("Installation request not found: %s") % request_id,
                "data": {},
            }

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        installation_request.completed_at = now
        installation_request.status = "completed" if success else "failed"
        installation_request.result_log = result_log

        packages = (
            db.query(InstallationPackage)
            .filter(InstallationPackage.installation_request_id == request_id)
            .all()
        )
        for package in packages:
            package.status = "completed" if success else "failed"
            package.completed_at = now

        db.commit()
        debug_logger.info(
            "Installation completion processed for request %s: %s",
            request_id,
            "success" if success else "failed",
        )
        return {
            "message_type": "installation_complete_ack",
            "timestamp": now.isoformat(),
            "request_id": request_id,
            "status": "recorded",
        }

    except Exception as e:
        debug_logger.exception(
            "Error processing installation_complete for request %s: %s",
            request_id,
            e,
        )
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "operation_failed",
            "message": _("Failed to record installation completion"),
            "data": {},
        }
