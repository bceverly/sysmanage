# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Data handlers for SysManage agent communication.

This package contains handlers for processing various types of agent messages,
organized into logical modules:
- os_hardware_handlers: OS version, hardware, and Ubuntu Pro updates
- user_access_handlers: User accounts and groups with Windows SID support
- software_package_handlers: Software inventory, package updates, and repositories
- infrastructure_handlers: Script execution, reboot status, certificates, and roles
- child_host_handlers: Child host (VM, container, WSL) management
- hostname_handler: Hostname change handling

All handlers are re-exported here for backwards compatibility.
"""

# Import from child_host_handlers
from backend.api.handlers.child_host_handlers import (
    handle_bhyve_initialize_result,
    handle_child_host_created,
    handle_child_host_creation_progress,
    handle_child_hosts_list_update,
    handle_kvm_initialize_result,
    handle_kvm_modules_disable_result,
    handle_kvm_modules_enable_result,
    handle_lxd_initialize_result,
    handle_virtualization_support_update,
    handle_vmm_initialize_result,
    handle_wsl_enable_result,
)

# Import from software_package_handlers
from backend.api.handlers.config_mgmt_handlers import handle_config_profile_result
from backend.api.handlers.query_pack_handlers import handle_query_pack_result
from backend.api.handlers.malware_handlers import (
    handle_malware_scan_result,
    handle_quarantine_result,
)

# Import from custom_metric_handlers (Custom Metrics & Graphs -- Slice 3b)
from backend.api.handlers.custom_metric_handlers import (
    handle_custom_metric_samples,
    handle_host_metrics,
)

# Import from time_status_handlers (Time synchronization -- 23.3)
from backend.api.handlers.compliance_evidence_handlers import (
    handle_compliance_evidence_update,
)
from backend.api.handlers.backup_handlers import (
    handle_backup_progress,
    handle_backup_storage_audit,
    handle_backup_result,
    handle_cloud_backup_progress,
    handle_cloud_backup_result,
    handle_offsite_cloud_progress,
    handle_offsite_cloud_result,
)
from backend.api.handlers.package_cleanup_handlers import handle_package_cleanup_result
from backend.api.handlers.hardware_health_handlers import (
    handle_hardware_health_update,
)
from backend.api.handlers.time_status_handlers import handle_time_status_update

# Import from network_discovery_handlers (Unenrolled Asset Discovery -- 21.6)
from backend.api.handlers.network_discovery_handlers import (
    handle_network_discovery_report,
)

# Import from hostname_handler
from backend.api.handlers.hostname_handler import handle_hostname_changed

# Import from infrastructure_handlers
from backend.api.handlers.infrastructure_handlers import (
    handle_host_certificates_update,
    handle_host_role_data_update,
    handle_reboot_status_update,
    handle_script_execution_result,
)

# Import from os_hardware_handlers
from backend.api.handlers.os_hardware_handlers import (
    handle_fips_compliance_update,
    handle_hardware_update,
    handle_os_version_update,
    handle_ubuntu_pro_update,
    is_new_os_version_combination,
)

# Import from process_handlers (Phase 13.3)
from backend.api.handlers.process_handlers import handle_process_status_update
from backend.api.handlers.commercial_antivirus_handlers import (
    handle_commercial_antivirus_status_update,
)
from backend.api.handlers.software_package_handlers import (
    handle_antivirus_status_update,
    handle_firewall_status_update,
    handle_graylog_status_update,
    handle_installation_complete,
    handle_package_collection,
    handle_package_updates_update,
    handle_software_update,
    handle_third_party_repository_update,
)

# Import from user_access_handlers
from backend.api.handlers.user_access_handlers import (
    SYSTEM_USERNAMES,
    handle_user_access_update,
)

__all__ = [
    # OS and Hardware handlers
    "is_new_os_version_combination",
    "handle_os_version_update",
    "handle_hardware_update",
    "handle_fips_compliance_update",
    "handle_ubuntu_pro_update",
    # User Access handlers
    "SYSTEM_USERNAMES",
    "handle_user_access_update",
    # Software and Package handlers
    "handle_software_update",
    "handle_package_updates_update",
    "handle_package_collection",
    "handle_third_party_repository_update",
    "handle_config_profile_result",
    "handle_query_pack_result",
    "handle_malware_scan_result",
    "handle_quarantine_result",
    "handle_antivirus_status_update",
    "handle_commercial_antivirus_status_update",
    "handle_firewall_status_update",
    "handle_graylog_status_update",
    "handle_process_status_update",
    "handle_installation_complete",
    # Infrastructure handlers
    "handle_script_execution_result",
    "handle_reboot_status_update",
    "handle_host_certificates_update",
    "handle_host_role_data_update",
    # Child host handlers
    "handle_virtualization_support_update",
    "handle_child_hosts_list_update",
    "handle_child_host_creation_progress",
    "handle_child_host_created",
    "handle_wsl_enable_result",
    "handle_lxd_initialize_result",
    "handle_vmm_initialize_result",
    "handle_kvm_initialize_result",
    "handle_bhyve_initialize_result",
    "handle_kvm_modules_enable_result",
    "handle_kvm_modules_disable_result",
    # Hostname handler
    "handle_hostname_changed",
    # Custom Metrics & Graphs handlers (Slice 3b)
    "handle_custom_metric_samples",
    "handle_host_metrics",
    "handle_time_status_update",
    "handle_hardware_health_update",
    "handle_compliance_evidence_update",
    "handle_backup_result",
    "handle_backup_progress",
    "handle_backup_storage_audit",
    "handle_cloud_backup_result",
    "handle_cloud_backup_progress",
    "handle_offsite_cloud_result",
    "handle_offsite_cloud_progress",
    "handle_package_cleanup_result",
    "handle_network_discovery_report",
]
