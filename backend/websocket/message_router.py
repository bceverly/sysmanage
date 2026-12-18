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
from backend.websocket import message_bounds
from backend.websocket.messages import MessageType

logger = get_logger(__name__)


async def _route_package_updates_update(
    db: Session, mock_connection: Any, message_data: Dict[str, Any]
) -> None:
    await handle_package_updates_update(db, mock_connection, message_data)
    # Can the package manager install anything at all (2026-11-13)?
    package_manager_repair.store_for_host(
        db,
        getattr(mock_connection, "host_id", None),
        message_data.get("package_manager_health"),
    )


async def _route_third_party_repository_update(
    db: Session, mock_connection: Any, message_data: Dict[str, Any]
) -> None:
    await handle_third_party_repository_update(db, mock_connection, message_data)
    # Every enabled package source, for restore drills (27.2).
    package_sources.record(db, getattr(mock_connection, "host_id", None), message_data)


async def _route_package_manager_health(  # NOSONAR - the router awaits it
    db: Session, mock_connection: Any, message_data: Dict[str, Any]
) -> None:
    # Its own message (2026-11-19): riding only on the update scan, a
    # half-configured kernel showed healthy for hours.
    package_manager_repair.store_for_host(
        db, getattr(mock_connection, "host_id", None), message_data
    )


def _handler_table() -> Dict[str, Any]:
    """Message type -> the module-level handler that processes it.

    Built per call, so a handler patched on this module is the one that
    runs.  AVAILABLE_PACKAGES_DELTA is an incremental catalog update:
    rejected server-side if its base fingerprint is not the catalog we hold;
    the agent responds by sending a full catalog, so a rejection costs size,
    never accuracy.
    """
    table = {
        MessageType.OS_VERSION_UPDATE: handle_os_version_update,
        MessageType.HARDWARE_UPDATE: handle_hardware_update,
        MessageType.FIPS_COMPLIANCE_UPDATE: handle_fips_compliance_update,
        MessageType.USER_ACCESS_UPDATE: handle_user_access_update,
        MessageType.SOFTWARE_INVENTORY_UPDATE: handle_software_update,
        MessageType.PACKAGE_UPDATES_UPDATE: _route_package_updates_update,
        MessageType.AVAILABLE_PACKAGES_BATCH_START: handle_packages_batch_start,
        MessageType.AVAILABLE_PACKAGES_BATCH: handle_packages_batch,
        MessageType.AVAILABLE_PACKAGES_BATCH_END: handle_packages_batch_end,
        MessageType.AVAILABLE_PACKAGES_DELTA: handle_packages_delta,
        MessageType.SCRIPT_EXECUTION_RESULT: handle_script_execution_result,
        MessageType.REBOOT_STATUS_UPDATE: handle_reboot_status_update,
        MessageType.HOST_CERTIFICATES_UPDATE: handle_host_certificates_update,
        MessageType.ROLE_DATA: handle_host_role_data_update,
        MessageType.THIRD_PARTY_REPOSITORY_UPDATE: _route_third_party_repository_update,
        MessageType.ANTIVIRUS_STATUS_UPDATE: handle_antivirus_status_update,
        MessageType.COMMERCIAL_ANTIVIRUS_STATUS_UPDATE: handle_commercial_antivirus_status_update,
        MessageType.FIREWALL_STATUS_UPDATE: handle_firewall_status_update,
        MessageType.GRAYLOG_STATUS_UPDATE: handle_graylog_status_update,
        MessageType.PROCESS_STATUS_UPDATE: handle_process_status_update,
        MessageType.CUSTOM_METRIC_SAMPLES: handle_custom_metric_samples,
        MessageType.HOST_METRICS: handle_host_metrics,
        MessageType.TIME_STATUS_UPDATE: handle_time_status_update,
        MessageType.PACKAGE_MANAGER_HEALTH: _route_package_manager_health,
        MessageType.HARDWARE_HEALTH_UPDATE: handle_hardware_health_update,
        MessageType.COMPLIANCE_EVIDENCE_UPDATE: handle_compliance_evidence_update,
        MessageType.BACKUP_RESULT: handle_backup_result,
        MessageType.BACKUP_PROGRESS: handle_backup_progress,
        MessageType.BACKUP_STORAGE_AUDIT: handle_backup_storage_audit,
        MessageType.CLOUD_BACKUP_RESULT: handle_cloud_backup_result,
        MessageType.CLOUD_BACKUP_PROGRESS: handle_cloud_backup_progress,
        MessageType.OFFSITE_CLOUD_RESULT: handle_offsite_cloud_result,
        MessageType.OFFSITE_CLOUD_PROGRESS: handle_offsite_cloud_progress,
        MessageType.PACKAGE_CLEANUP_RESULT: handle_package_cleanup_result,
        MessageType.NETWORK_DISCOVERY_REPORT: handle_network_discovery_report,
        MessageType.HOSTNAME_CHANGED: handle_hostname_changed,
        MessageType.VIRTUALIZATION_SUPPORT_UPDATE: handle_virtualization_support_update,
        MessageType.CHILD_HOST_LIST_UPDATE: handle_child_hosts_list_update,
        MessageType.CHILD_HOST_CREATION_PROGRESS: handle_child_host_creation_progress,
        MessageType.CHILD_HOST_CREATED: handle_child_host_created,
        MessageType.COMMAND_RESULT: handle_command_result,
        MessageType.COMMAND_ACKNOWLEDGMENT: handle_command_acknowledgment,
        MessageType.UPDATE_APPLY_RESULT: handle_update_apply_result,
        MessageType.INSTALLATION_COMPLETE: handle_installation_complete,
        MessageType.VMM_INITIALIZED: handle_vmm_initialize_result,
        MessageType.KVM_INITIALIZED: handle_kvm_initialize_result,
        MessageType.BHYVE_INITIALIZED: handle_bhyve_initialize_result,
        MessageType.KVM_MODULES_ENABLED: handle_kvm_modules_enable_result,
        MessageType.KVM_MODULES_DISABLED: handle_kvm_modules_disable_result,
    }
    return {member.value: handler for member, handler in table.items()}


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
    try:
        handler = _handler_table().get(
            str(getattr(message_type, "value", message_type))
        )
        if handler is None:
            logger.warning(_("Unknown message type in queue: %s"), message_type)
            return False
        # 28.5: the biggest inventory messages, cut to their size bounds.
        message_data = message_bounds.bound(
            message_type, message_data, getattr(mock_connection, "host_id", None)
        )
        await handler(db, mock_connection, message_data)
        return True

    except Exception as e:
        logger.exception(
            _("Error routing message type %(message_type)s: %(error)s"),
            {"message_type": message_type, "error": str(e)},
            exc_info=True,
        )
        return False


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
