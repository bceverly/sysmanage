# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
OS and Hardware data handlers for SysManage agent communication.
Handles OS version, hardware, and Ubuntu Pro update messages.
"""

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import delete, update
from sqlalchemy.orm import Session

from backend.services import disk_space
from backend.services.storage_sizes import device_sizes
from backend.api.error_constants import error_host_not_registered
from backend.i18n import _
from backend.persistence.models import (
    AvailablePackage,
    Host,
    NetworkInterface,
    StorageDevice,
    UbuntuProInfo,
    UbuntuProService,
)
from backend.services import ubuntu_pro_auto_attach
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

# Logger for debugging - use existing root logger configuration
debug_logger = logging.getLogger("debug_logger")
logger = logging.getLogger(__name__)

# Initialize queue operations
queue_ops = QueueOperations()


def _apply_image_mode_fields(host, os_info) -> None:
    """Persist image-mode (bootc / rpm-ostree) state onto the host row (Phase 17.3).

    The agent reports these inside the nested ``os_info`` payload. Only a Linux
    host that ran detection carries the ``is_image_mode`` key, so its absence
    leaves the columns untouched (non-Linux / older agents). When present but
    False (a host that left image mode) the image fields are cleared.
    """
    if not isinstance(os_info, dict) or "is_image_mode" not in os_info:
        return
    is_image_mode = bool(os_info.get("is_image_mode"))
    host.is_image_mode = is_image_mode
    host.image_backend = os_info.get("image_backend") if is_image_mode else None
    host.booted_image_ref = os_info.get("booted_image_ref") if is_image_mode else None
    host.booted_image_digest = (
        os_info.get("booted_image_digest") if is_image_mode else None
    )
    host.staged_image_ref = os_info.get("staged_image_ref") if is_image_mode else None
    host.staged_image_digest = (
        os_info.get("staged_image_digest") if is_image_mode else None
    )
    host.rollback_available = (
        os_info.get("rollback_available") if is_image_mode else None
    )
    host.image_mode_updated_at = datetime.now(timezone.utc).replace(tzinfo=None)


async def is_new_os_version_combination(  # NOSONAR
    db: Session, os_name: str, os_version: str, host_id=None
) -> bool:
    """
    Should we ask this host for its package catalog?

    True when we hold NO catalog for it yet.  Now that the catalog is stored per
    host, the question is per host: "has THIS host reported?", not "has any host
    running this OS reported?".  The OS-level form under-triggered -- a second
    host of an already-known OS was never asked, so its own catalog (which can
    legitimately differ: different enabled repositories) never arrived.

    ``host_id`` is optional so callers that genuinely want the OS-level question
    keep working; without it this falls back to the old behavior.

    CAUTION when changing this: the answer drives an automatic full-catalog
    request, and the ingest deletes before it inserts.  A predicate that goes
    True while a catalog is mid-flight (or that never goes False because the
    catalog is being rejected) is a request loop -- that is exactly how 9.4 GB
    of rejected traffic accumulated in eight days.
    """
    if not os_name or not os_version:
        return False

    query = db.query(AvailablePackage)
    if host_id is not None:
        query = query.filter(AvailablePackage.host_id == str(host_id))
    else:
        query = query.filter(
            AvailablePackage.os_name == os_name,
            AvailablePackage.os_version == os_version,
        )

    return query.first() is None


async def handle_os_version_update(  # NOSONAR
    db: Session, connection, message_data: dict
):
    """Handle OS version update message from agent."""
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

    # Check if we have any way to identify the host
    has_hostname = hasattr(connection, "hostname") and connection.hostname
    has_ipv4 = hasattr(connection, "ipv4") and connection.ipv4
    has_websocket_client = (
        hasattr(connection, "websocket")
        and hasattr(connection.websocket, "client")
        and connection.websocket.client
    )

    # If we have no way to identify the host, return early without acknowledgment
    if not has_hostname and not has_ipv4 and not has_websocket_client:
        debug_logger.warning("OS version update received with no host identification")
        return {
            "message_type": "error",
            "error_type": "no_host_identification",
            "message": _("No host identification available"),
            "data": {},
        }

    # For test compatibility - check for hostname instead of host_id if needed
    if not hasattr(connection, "host_id") or not connection.host_id:
        # Try to find host by hostname first
        if has_hostname:
            host = db.query(Host).filter(Host.fqdn == connection.hostname).first()
            if host:
                connection.host_id = host.id
            else:
                return {
                    "message_type": "error",
                    "error_type": "host_not_registered",
                    "message": error_host_not_registered(),
                    "data": {},
                }
        # If no hostname, try IP lookup via websocket client
        elif has_websocket_client:
            client_ip = connection.websocket.client.host
            host = db.query(Host).filter(Host.ipv4 == client_ip).first()
            if host:
                connection.host_id = host.id
                connection.hostname = host.fqdn
            else:
                return {
                    "message_type": "error",
                    "error_type": "host_not_registered",
                    "message": error_host_not_registered(),
                    "data": {},
                }
        else:
            return {
                "message_type": "error",
                "error_type": "host_not_registered",
                "message": error_host_not_registered(),
                "data": {},
            }

    try:
        # Extract OS information mapping message fields to database columns
        os_info = {
            "platform": message_data.get("platform"),
            "platform_release": message_data.get("platform_release"),
            "platform_version": message_data.get("platform_version"),
            "machine_architecture": message_data.get("machine_architecture"),
            "processor": message_data.get("processor"),
            "timezone": message_data.get("timezone"),
        }

        # Remove None values
        os_info = {k: v for k, v in os_info.items() if v is not None}

        # Handle os_info nested data as JSON in os_details field
        os_details = message_data.get("os_info")
        if os_details:
            os_info["os_details"] = json.dumps(os_details)

        if os_info:
            # Get the host object for tests compatibility
            host = db.query(Host).filter(Host.id == connection.host_id).first()
            if host:
                # Capture whether platform_release was unknown BEFORE this
                # message updates it.  Phase 10.4.4 default-mirror auto-
                # apply at register/approve time needs platform_release
                # to compare against MirrorKnownVersion.match_regex; if
                # the host was registered before the agent reported its
                # OS (the common cloud-init path), the apply call ran
                # against an empty regex target and dispatched nothing.
                # The NULL→non-NULL transition here is the right moment
                # to retry exactly once.
                platform_release_was_unknown = not host.platform_release

                # Update host object attributes for test compatibility
                for key, value in os_info.items():
                    if key != "os_details":  # Skip JSON field for direct assignment
                        setattr(host, key, value)
                if "os_details" in os_info:
                    host.os_details = os_info["os_details"]

                # Set timestamp
                host.os_version_updated_at = datetime.now(timezone.utc).replace(
                    tzinfo=None
                )

                # Phase 17.3: persist image-mode (bootc / rpm-ostree) state that
                # the agent reports inside the nested os_info payload onto
                # dedicated host columns, so the UI and the package-update gate
                # can read it without parsing JSON.
                _apply_image_mode_fields(host, os_details)

                # Process Ubuntu Pro information if present
                await handle_ubuntu_pro_update(db, connection, message_data, host)

                # Commit changes
                db.commit()
                db.refresh(host)

                # Phase 10.4.4 close-out -- retry default-mirror auto-
                # apply now that we finally know the host's OS.  Only
                # on the first-learn transition; subsequent
                # os_version_update messages do not re-trigger (the
                # operator may have intentionally moved mirrors after
                # the initial apply and we don't want to clobber that).
                if (
                    platform_release_was_unknown
                    and host.platform_release
                    and host.approval_status == "approved"
                ):
                    try:
                        from backend.api.repository_mirroring import (  # pylint: disable=import-outside-toplevel
                            apply_default_mirrors_for_new_host,
                        )

                        dispatched = apply_default_mirrors_for_new_host(str(host.id))
                        if dispatched:
                            debug_logger.info(
                                "Default-mirror auto-apply retried for host %s after first OS learn -- dispatched %d plan(s)",
                                host.fqdn,
                                len(dispatched),
                            )
                    except (
                        Exception
                    ) as exc:  # pylint: disable=broad-except  # nosec B110 - mirror auto-apply is best-effort
                        debug_logger.warning(
                            "Default-mirror auto-apply retry failed for host %s: %s",
                            host.fqdn,
                            exc,
                        )

                # Check if this is a new OS/version combination and trigger automatic package collection
                # Use the same logic as package handlers to determine OS name from os_details JSON
                os_name = None
                os_version = None

                # Try to extract OS name from os_details JSON first (agent sends this)
                os_details = message_data.get("os_info")
                if os_details:
                    # Look for distribution name in os_info
                    os_name = os_details.get("distribution") or os_details.get("name")

                # Fall back to platform fields if not found in os_info
                if not os_name:
                    os_name = message_data.get("platform") or host.platform
                if not os_version:
                    os_version = (
                        message_data.get("platform_release") or host.platform_release
                    )

                if os_name and os_version:
                    is_new_combination = await is_new_os_version_combination(
                        db, os_name, os_version, host_id=host.id
                    )
                    if is_new_combination:
                        debug_logger.info(
                            "New OS/version combination detected: %s %s - triggering automatic package collection",
                            os_name,
                            os_version,
                        )

                        # Import necessary module for creating command message
                        from backend.websocket.messages import create_command_message

                        # Hand back the fingerprint of the catalog this host
                        # last delivered.  If its freshly-scanned catalog still
                        # hashes to this, it skips transmitting ~89k packages
                        # (~11 MB) we already hold.  NULL/absent => send
                        # unconditionally, which is the safe direction.
                        command_message = create_command_message(
                            command_type="collect_available_packages",
                            parameters={
                                "known_fingerprint": host.available_packages_fingerprint
                            },
                        )

                        # Enqueue command to this host
                        try:
                            queue_ops.enqueue_message(
                                message_type="command",
                                message_data=command_message,
                                direction=QueueDirection.OUTBOUND,
                                host_id=host.id,
                                db=db,
                            )
                            debug_logger.info(
                                "Automatic package collection command queued for host %s (%s %s)",
                                host.fqdn,
                                os_name,
                                os_version,
                            )
                        except Exception as e:
                            debug_logger.exception(
                                "Error queueing automatic package collection command for host %s: %s",
                                host.fqdn,
                                str(e),
                            )

            debug_logger.info(
                "OS version updated for host %s: %s", connection.host_id, os_info
            )

            # Send acknowledgment to agent
            ack_message = {
                "message_type": "ack",
                "message_id": message_data.get("message_id", "unknown"),
                "data": {"status": "os_version_updated"},
            }
            await connection.send_message(ack_message)

            return {
                "message_type": "success",
                "result": _("os_version_updated"),
            }

        return {
            "message_type": "error",
            "error_type": "no_os_info",
            "message": _("No OS information provided"),
            "data": {},
        }

    except Exception as e:
        debug_logger.exception("Error updating OS version: %s", e)
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "os_update_failed",
            "message": _("Failed to update OS version"),
            "data": {},
        }


def _record_machine_identity(db: Session, host_id, raw) -> None:
    """Record the reported hardware identity and link the host's machine."""
    from backend.services import machine_identity  # noqa: PLC0415

    try:
        host = db.get(Host, host_id)
        if host is not None:
            machine_identity.record_identity(db, host, raw)
            db.commit()
    except Exception as exc:  # pylint: disable=broad-except
        db.rollback()
        logger.exception(
            "Could not record the hardware identity for host %s: %s", host_id, exc
        )


async def handle_hardware_update(  # NOSONAR
    db: Session, connection, message_data: dict
):
    """Handle hardware information update message from agent."""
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
        # Map hardware data from agent message to database fields
        hardware_updates = {}

        # Map CPU information
        cpu_vendor = message_data.get("cpu_vendor")
        if cpu_vendor is not None:
            hardware_updates["cpu_vendor"] = cpu_vendor

        cpu_model = message_data.get("cpu_model")
        if cpu_model is not None:
            hardware_updates["cpu_model"] = cpu_model

        cpu_cores = message_data.get("cpu_cores")
        if cpu_cores is not None:
            hardware_updates["cpu_cores"] = cpu_cores

        cpu_threads = message_data.get("cpu_threads")
        if cpu_threads is not None:
            hardware_updates["cpu_threads"] = cpu_threads

        cpu_frequency_mhz = message_data.get("cpu_frequency_mhz")
        if cpu_frequency_mhz is not None:
            hardware_updates["cpu_frequency_mhz"] = cpu_frequency_mhz

        # Map memory information
        memory_total_mb = message_data.get("memory_total_mb")
        if memory_total_mb is not None:
            hardware_updates["memory_total_mb"] = memory_total_mb
        swap_total_mb = message_data.get("swap_total_mb")
        if swap_total_mb is not None:
            hardware_updates["swap_total_mb"] = swap_total_mb

        # Map JSON detail fields
        hardware_details = message_data.get("hardware_details")
        if hardware_details is not None:
            hardware_updates["hardware_details"] = (
                json.dumps(hardware_details)
                if isinstance(hardware_details, dict)
                else hardware_details
            )

        storage_details = message_data.get("storage_details")
        if storage_details is not None:
            hardware_updates["storage_details"] = (
                json.dumps(storage_details)
                if isinstance(storage_details, dict)
                else storage_details
            )

        network_details = message_data.get("network_details")
        if network_details is not None:
            hardware_updates["network_details"] = (
                json.dumps(network_details)
                if isinstance(network_details, dict)
                else network_details
            )

        # Update hardware information if we have any data
        if hardware_updates:
            hardware_updates["hardware_updated_at"] = datetime.now(
                timezone.utc
            ).replace(tzinfo=None)

            stmt = (
                update(Host)
                .where(Host.id == connection.host_id)
                .values(**hardware_updates)
            )
            db.execute(stmt)
            db.commit()  # Commit hardware updates immediately

            debug_logger.info(
                "Hardware fields updated for host %s: %s",
                connection.host_id,
                list(hardware_updates.keys()),
            )

        # Phase 23.2: which machine this host runs on.  Its own guard -- a bad
        # identity must not cost the rest of the hardware update.
        if "hardware_identity" in message_data:
            _record_machine_identity(
                db, connection.host_id, message_data.get("hardware_identity")
            )

        # Handle network interfaces
        network_interfaces = message_data.get("network_interfaces", [])
        if network_interfaces:
            # Delete existing interfaces for this host
            db.execute(
                delete(NetworkInterface).where(
                    NetworkInterface.host_id == connection.host_id
                )
            )

            # Add new interfaces
            for interface in network_interfaces:
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                # Extract IPv4 and IPv6 addresses from agent's ip_addresses list
                ip_addresses = interface.get("ip_addresses", [])
                ipv4_address = None
                ipv6_address = None

                for ip in ip_addresses:
                    if ":" in ip:  # IPv6
                        if not ipv6_address:  # Take first IPv6
                            ipv6_address = ip
                    elif "." in ip:  # IPv4
                        if not ipv4_address:  # Take first IPv4
                            ipv4_address = ip

                network_interface = NetworkInterface(
                    host_id=connection.host_id,
                    interface_name=interface.get("name"),
                    ipv4_address=ipv4_address or interface.get("ipv4_address"),
                    ipv6_address=ipv6_address or interface.get("ipv6_address"),
                    mac_address=interface.get("mac_address"),
                    netmask=interface.get("subnet_mask"),
                    mtu=interface.get("mtu"),
                    speed_mbps=interface.get("speed_mbps"),
                    # Map agent's is_active field to database's is_up field
                    is_up=interface.get("is_active", False),
                    last_updated=now,
                )
                db.add(network_interface)
            _recorrelate_discovered_assets(db, connection.host_id)

        # Handle storage devices
        storage_devices = message_data.get("storage_devices", [])
        if storage_devices:
            # Delete existing storage devices for this host
            db.execute(
                delete(StorageDevice).where(StorageDevice.host_id == connection.host_id)
            )

            # Add new storage devices
            for device in storage_devices:
                # An agent's error entry has no name; storing it broke the
                # whole update (x13s without wmic, 2026-12-01).
                if not isinstance(device, dict) or not device.get("name"):
                    continue
                now = datetime.now(timezone.utc).replace(tzinfo=None)

                # Determine if device is physical based on device type
                device_type = device.get("device_type", "unknown")

                # Note: Physical vs logical detection is now handled in host_utils.py
                # This legacy logic is kept for backwards compatibility

                # Every agent's shape (storage_sizes): until 2026-11-20 no
                # Linux or Windows host's sizes, and no filesystem, landed.
                sizes = device_sizes(device)
                storage_device = StorageDevice(
                    host_id=connection.host_id,
                    device_name=device.get("name"),
                    device_type=device_type,
                    total_size_bytes=sizes["total"],
                    used_size_bytes=sizes["used"],
                    available_size_bytes=sizes["available"],
                    filesystem=sizes["filesystem"],
                    mount_point=device.get("mount_point"),
                    last_updated=now,
                )
                db.add(storage_device)
            # Its fullest filesystem, for the nearly-full warning (2026-11-20).
            disk_space.record_from_storage(
                db.get(Host, connection.host_id), storage_devices
            )

        db.commit()

        debug_logger.info("Hardware updated for host %s", connection.host_id)

        return {
            "message_type": "success",
            "result": _("hardware_updated"),
        }

    except Exception as e:
        debug_logger.exception("Error updating hardware: %s", e)
        db.rollback()
        return {
            "message_type": "error",
            "error_type": "hardware_update_failed",
            "message": _("Failed to update hardware information"),
            "data": {},
        }


async def handle_ubuntu_pro_update(  # NOSONAR
    db: Session, _connection, message_data: dict, host: Host
):
    """Handle Ubuntu Pro information update from agent OS version message."""
    try:
        # Extract Ubuntu Pro information from the os_info nested data
        os_details = message_data.get("os_info", {})
        ubuntu_pro_data = os_details.get("ubuntu_pro")

        if not ubuntu_pro_data:
            debug_logger.debug("No Ubuntu Pro data found for host %s", host.id)
            return

        debug_logger.info("Processing Ubuntu Pro data for host %s", host.id)

        # Clear existing Ubuntu Pro data for this host
        db.execute(delete(UbuntuProInfo).where(UbuntuProInfo.host_id == host.id))

        now = datetime.now(timezone.utc).replace(tzinfo=None)

        # Parse expires field if present
        expires_at = None
        if ubuntu_pro_data.get("expires"):
            try:
                # Handle potential date parsing if needed
                expires_str = ubuntu_pro_data.get("expires")
                if expires_str and expires_str != "n/a":
                    # Ubuntu Pro dates are typically in ISO format
                    expires_at = datetime.fromisoformat(
                        expires_str.replace("Z", "+00:00")
                    )
            except (ValueError, AttributeError) as e:
                debug_logger.warning("Failed to parse Ubuntu Pro expires date: %s", e)

        # Parse optional livepatch detail (present only when the livepatch
        # service is enabled on the host).
        livepatch = ubuntu_pro_data.get("livepatch") or {}
        livepatch_last_check = None
        if livepatch.get("last_check"):
            try:
                livepatch_last_check = datetime.fromisoformat(
                    str(livepatch["last_check"]).replace("Z", "+00:00")
                ).replace(tzinfo=None)
            except (ValueError, AttributeError):
                livepatch_last_check = None
        livepatch_fixes = livepatch.get("fixes")
        livepatch_fixes_json = json.dumps(livepatch_fixes) if livepatch_fixes else None

        # Create Ubuntu Pro info record
        ubuntu_pro_info = UbuntuProInfo(
            host_id=host.id,
            attached=ubuntu_pro_data.get("attached", False),
            subscription_name=ubuntu_pro_data.get("version"),
            expires=expires_at,
            account_name=ubuntu_pro_data.get("account_name"),
            contract_name=ubuntu_pro_data.get("contract_name"),
            tech_support_level=ubuntu_pro_data.get("tech_support_level"),
            livepatch_enabled=bool(livepatch.get("enabled", False)),
            livepatch_client_version=livepatch.get("client_version") or None,
            livepatch_patch_state=livepatch.get("patch_state") or None,
            livepatch_check_state=livepatch.get("check_state") or None,
            livepatch_patch_version=livepatch.get("patch_version") or None,
            livepatch_kernel=livepatch.get("kernel") or None,
            livepatch_last_check=livepatch_last_check,
            livepatch_fixes=livepatch_fixes_json,
            created_at=now,
            updated_at=now,
        )
        db.add(ubuntu_pro_info)

        # Flush to get the ID for services
        db.flush()

        # Process Ubuntu Pro services
        services = ubuntu_pro_data.get("services", [])
        debug_logger.debug(
            "Processing %d Ubuntu Pro services for storage in database", len(services)
        )

        for i, service_data in enumerate(services):
            service_name = service_data.get("name", "")
            debug_logger.debug(
                "Storing service %d/%d: %s (status=%s, available=%s)",
                i + 1,
                len(services),
                service_name,
                service_data.get("status", "disabled"),
                service_data.get("available", False),
            )

            ubuntu_pro_service = UbuntuProService(
                ubuntu_pro_info_id=ubuntu_pro_info.id,
                service_name=service_name,
                status=service_data.get("status", "disabled"),
                entitled=str(service_data.get("entitled", False)).lower(),
                created_at=now,
                updated_at=now,
            )
            db.add(ubuntu_pro_service)

        debug_logger.debug(
            "Completed adding all %d Ubuntu Pro services to database session",
            len(services),
        )

        ubuntu_pro_auto_attach.consider(
            db, host, bool(ubuntu_pro_data.get("attached", False))
        )

        debug_logger.info(
            "Ubuntu Pro data processed for host %s: attached=%s, services=%d",
            host.id,
            ubuntu_pro_data.get("attached", False),
            len(services),
        )
    except Exception as e:
        debug_logger.exception(
            "Error processing Ubuntu Pro data for host %s: %s", host.id, e
        )
        # Don't re-raise - let the main OS update continue


async def handle_fips_compliance_update(db: Session, connection, message_data: dict):
    """Handle a FIPS compliance-mode status update from an agent (Phase 14.4).

    Detection is OSS: every agent reports its FIPS posture; we persist it on the
    host so the fleet dashboard + per-host tab can surface it.  Enabling/
    disabling FIPS is the Enterprise-gated action (see backend/api/fips_actions).
    """
    from backend.utils.host_validation import validate_host_id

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

    updates = {"fips_updated_at": datetime.now(timezone.utc).replace(tzinfo=None)}
    for field in (
        "fips_status",
        "fips_enabled",
        "fips_available",
        "fips_kernel_enforced",
        "fips_vendor",
        "fips_package_version",
    ):
        # The agent sends keys without the "fips_" prefix (status, enabled, …).
        value = message_data.get(field[len("fips_") :])
        if value is not None:
            updates[field] = value

    db.execute(update(Host).where(Host.id == connection.host_id).values(**updates))
    db.commit()
    debug_logger.info(
        "FIPS status updated for host %s: %s",
        connection.host_id,
        updates.get("fips_status"),
    )
    return {"message_type": "ack", "data": {"success": True}}


def _recorrelate_discovered_assets(db, host_id) -> None:
    """21.6 S2: a changed interface inventory can make a discovered device
    managed (its host just enrolled) or unmanaged again. Never fails the
    hardware update it rides on."""
    try:
        from backend.services import asset_discovery_service  # noqa: PLC0415

        db.flush()
        asset_discovery_service.recorrelate_host(db, host_id)
    except Exception:  # pylint: disable=broad-except
        logger.exception("discovered-asset re-correlation failed for host %s", host_id)
