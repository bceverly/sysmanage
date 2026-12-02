# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Message routing logic for SysManage.
Routes messages to appropriate handlers based on message type.
"""

from typing import Any, Dict

from sqlalchemy.orm import Session

from backend.api.handlers import (
    handle_antivirus_status_update,
    handle_bhyve_initialize_result,
    handle_child_host_created,
    handle_child_host_creation_progress,
    handle_child_hosts_list_update,
    handle_commercial_antivirus_status_update,
    handle_custom_metric_samples,
    handle_host_metrics,
    handle_time_status_update,
    handle_compliance_evidence_update,
    handle_backup_progress,
    handle_backup_storage_audit,
    handle_backup_result,
    handle_cloud_backup_progress,
    handle_offsite_cloud_progress,
    handle_offsite_cloud_result,
    handle_package_cleanup_result,
    handle_cloud_backup_result,
    handle_hardware_health_update,
    handle_network_discovery_report,
    handle_fips_compliance_update,
    handle_firewall_status_update,
    handle_graylog_status_update,
    handle_hardware_update,
    handle_host_certificates_update,
    handle_host_role_data_update,
    handle_hostname_changed,
    handle_installation_complete,
    handle_kvm_initialize_result,
    handle_kvm_modules_disable_result,
    handle_kvm_modules_enable_result,
    handle_os_version_update,
    handle_package_updates_update,
    handle_process_status_update,
    handle_reboot_status_update,
    handle_script_execution_result,
    handle_software_update,
    handle_third_party_repository_update,
    handle_user_access_update,
    handle_virtualization_support_update,
    handle_vmm_initialize_result,
)
from backend.api.message_handlers import (
    handle_command_acknowledgment,
    handle_command_result,
)
from backend.api.package_handlers import (
    handle_packages_batch,
    handle_packages_batch_end,
    handle_packages_batch_start,
    handle_packages_delta,
)
from backend.api.update_handlers import handle_update_apply_result
from backend.services import package_manager_repair, package_sources
from backend.i18n import _
from backend.utils.verbosity_logger import get_logger
from backend.websocket.messages import MessageType

logger = get_logger(__name__)


async def route_inbound_message(  # NOSONAR
    message_type: str, db: Session, mock_connection: Any, message_data: Dict[str, Any]
) -> bool:
    """
    Route an inbound message to the appropriate handler.

    Args:
        message_type: The type of message to route
        db: Database session
        mock_connection: Mock connection object for handlers
        message_data: The message data to process

    Returns:
        True if message was successfully processed, False otherwise
    """
    success = False

    try:
        if message_type == MessageType.OS_VERSION_UPDATE:
            await handle_os_version_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.HARDWARE_UPDATE:
            await handle_hardware_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.FIPS_COMPLIANCE_UPDATE:
            await handle_fips_compliance_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.USER_ACCESS_UPDATE:
            await handle_user_access_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.SOFTWARE_INVENTORY_UPDATE:
            await handle_software_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.PACKAGE_UPDATES_UPDATE:
            await handle_package_updates_update(db, mock_connection, message_data)
            # Can the package manager install anything at all (2026-11-13)?
            package_manager_repair.store_for_host(
                db,
                getattr(mock_connection, "host_id", None),
                message_data.get("package_manager_health"),
            )
            success = True

        elif message_type == MessageType.AVAILABLE_PACKAGES_BATCH_START:
            await handle_packages_batch_start(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.AVAILABLE_PACKAGES_BATCH:
            await handle_packages_batch(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.AVAILABLE_PACKAGES_BATCH_END:
            await handle_packages_batch_end(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.AVAILABLE_PACKAGES_DELTA:
            # Incremental catalog update.  Rejected server-side if its base
            # fingerprint is not the catalog we hold; the agent responds by
            # sending a full catalog, so a rejection costs size, never accuracy.
            await handle_packages_delta(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.SCRIPT_EXECUTION_RESULT:
            await handle_script_execution_result(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.REBOOT_STATUS_UPDATE:
            await handle_reboot_status_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.HOST_CERTIFICATES_UPDATE:
            await handle_host_certificates_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.ROLE_DATA:
            await handle_host_role_data_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.THIRD_PARTY_REPOSITORY_UPDATE:
            await handle_third_party_repository_update(
                db, mock_connection, message_data
            )
            # Every enabled package source, for restore drills (27.2).
            package_sources.record(
                db, getattr(mock_connection, "host_id", None), message_data
            )
            success = True

        elif message_type == MessageType.ANTIVIRUS_STATUS_UPDATE:
            await handle_antivirus_status_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.COMMERCIAL_ANTIVIRUS_STATUS_UPDATE:
            await handle_commercial_antivirus_status_update(
                db, mock_connection, message_data
            )
            success = True

        elif message_type == MessageType.FIREWALL_STATUS_UPDATE:
            await handle_firewall_status_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.GRAYLOG_STATUS_UPDATE:
            await handle_graylog_status_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.PROCESS_STATUS_UPDATE:
            await handle_process_status_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.CUSTOM_METRIC_SAMPLES:
            await handle_custom_metric_samples(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.HOST_METRICS:
            await handle_host_metrics(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.TIME_STATUS_UPDATE:
            await handle_time_status_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.PACKAGE_MANAGER_HEALTH:
            # Its own message (2026-11-19): riding only on the update scan, a
            # half-configured kernel showed healthy for hours.
            package_manager_repair.store_for_host(
                db, getattr(mock_connection, "host_id", None), message_data
            )
            success = True

        elif message_type == MessageType.HARDWARE_HEALTH_UPDATE:
            await handle_hardware_health_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.COMPLIANCE_EVIDENCE_UPDATE:
            await handle_compliance_evidence_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.BACKUP_RESULT:
            await handle_backup_result(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.BACKUP_PROGRESS:
            await handle_backup_progress(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.BACKUP_STORAGE_AUDIT:
            await handle_backup_storage_audit(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.CLOUD_BACKUP_RESULT:
            await handle_cloud_backup_result(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.CLOUD_BACKUP_PROGRESS:
            await handle_cloud_backup_progress(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.OFFSITE_CLOUD_RESULT:
            await handle_offsite_cloud_result(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.OFFSITE_CLOUD_PROGRESS:
            await handle_offsite_cloud_progress(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.PACKAGE_CLEANUP_RESULT:
            await handle_package_cleanup_result(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.NETWORK_DISCOVERY_REPORT:
            await handle_network_discovery_report(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.HOSTNAME_CHANGED:
            await handle_hostname_changed(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.VIRTUALIZATION_SUPPORT_UPDATE:
            await handle_virtualization_support_update(
                db, mock_connection, message_data
            )
            success = True

        elif message_type == MessageType.CHILD_HOST_LIST_UPDATE:
            await handle_child_hosts_list_update(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.CHILD_HOST_CREATION_PROGRESS:
            await handle_child_host_creation_progress(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.CHILD_HOST_CREATED:
            await handle_child_host_created(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.COMMAND_RESULT:
            await handle_command_result(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.COMMAND_ACKNOWLEDGMENT:
            await handle_command_acknowledgment(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.UPDATE_APPLY_RESULT:
            await handle_update_apply_result(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.INSTALLATION_COMPLETE:
            await handle_installation_complete(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.VMM_INITIALIZED:
            await handle_vmm_initialize_result(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.KVM_INITIALIZED:
            await handle_kvm_initialize_result(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.BHYVE_INITIALIZED:
            await handle_bhyve_initialize_result(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.KVM_MODULES_ENABLED:
            await handle_kvm_modules_enable_result(db, mock_connection, message_data)
            success = True

        elif message_type == MessageType.KVM_MODULES_DISABLED:
            await handle_kvm_modules_disable_result(db, mock_connection, message_data)
            success = True

        else:
            logger.warning(_("Unknown message type in queue: %s"), message_type)
            success = False

    except Exception as e:
        logger.exception(
            _("Error routing message type %(message_type)s: %(error)s"),
            {"message_type": message_type, "error": str(e)},
            exc_info=True,
        )
        success = False

    return success


def log_message_data(message_type: str, message_data: Dict[str, Any]) -> None:
    """
    Log specific data for different message types.

    Args:
        message_type: The type of message
        message_data: The message data to log
    """
    if message_type == MessageType.HARDWARE_UPDATE:
        cpu_vendor = message_data.get("cpu_vendor", "N/A")
        cpu_model = message_data.get("cpu_model", "N/A")
        memory_mb = message_data.get("memory_total_mb", "N/A")
        storage_count = len(message_data.get("storage_devices", []))
        logger.info(
            "Hardware data - CPU: %s %s, Memory: %s MB, Storage: %s devices",
            cpu_vendor,
            cpu_model,
            memory_mb,
            storage_count,
        )
    elif message_type == MessageType.SOFTWARE_INVENTORY_UPDATE:
        total_packages = message_data.get("total_packages", 0)
        software_packages = message_data.get("software_packages", [])
        logger.info(
            "Software data - Total packages: %s, Sample: %s",
            total_packages,
            software_packages[0] if software_packages else "None",
        )
    elif message_type == MessageType.USER_ACCESS_UPDATE:
        total_users = message_data.get("total_users", 0)
        total_groups = message_data.get("total_groups", 0)
        logger.info(
            "User access data - Users: %s, Groups: %s",
            total_users,
            total_groups,
        )
