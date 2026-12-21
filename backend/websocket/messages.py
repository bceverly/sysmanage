# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Message protocol definitions for SysManage WebSocket communication.
Defines the structure and types of messages exchanged between server and agents.
"""

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict


class MessageType(str, Enum):
    """Types of messages in the SysManage protocol."""

    # Agent -> Server messages
    SYSTEM_INFO = "system_info"
    HEARTBEAT = "heartbeat"
    COMMAND_RESULT = "command_result"
    COMMAND_ACKNOWLEDGMENT = (
        "command_acknowledgment"  # Agent confirms receipt of command
    )
    ERROR = "error"
    OS_VERSION_UPDATE = "os_version_update"
    HARDWARE_UPDATE = "hardware_update"
    FIPS_COMPLIANCE_UPDATE = "fips_compliance_update"  # Phase 14.4
    USER_ACCESS_UPDATE = "user_access_update"
    SOFTWARE_INVENTORY_UPDATE = "software_inventory_update"
    PACKAGE_UPDATES_UPDATE = "package_updates_update"
    AVAILABLE_PACKAGES_UPDATE = "available_packages_update"
    AVAILABLE_PACKAGES_BATCH_START = "available_packages_batch_start"
    AVAILABLE_PACKAGES_BATCH = "available_packages_batch"
    AVAILABLE_PACKAGES_BATCH_END = "available_packages_batch_end"
    # Incremental catalog update: puts (added/changed) and takes (removed),
    # applied against a base identified by fingerprint.  See
    # backend/api/package_handlers.handle_packages_delta.
    AVAILABLE_PACKAGES_DELTA = "available_packages_delta"
    UPDATE_APPLY_RESULT = "update_apply_result"
    SCRIPT_EXECUTION_RESULT = "script_execution_result"
    REBOOT_STATUS_UPDATE = "reboot_status_update"
    DIAGNOSTIC_COLLECTION_RESULT = "diagnostic_collection_result"
    HOST_CERTIFICATES_UPDATE = "host_certificates_update"
    ROLE_DATA = "role_data"
    THIRD_PARTY_REPOSITORY_UPDATE = "third_party_repository_update"
    ANTIVIRUS_STATUS_UPDATE = "antivirus_status_update"
    COMMERCIAL_ANTIVIRUS_STATUS_UPDATE = "commercial_antivirus_status_update"
    FIREWALL_STATUS_UPDATE = "firewall_status_update"
    GRAYLOG_STATUS_UPDATE = "graylog_status_update"
    # Phase 13.3 -- running-process snapshot from the agent.
    PROCESS_STATUS_UPDATE = "process_status_update"
    # Custom Metrics & Graphs (Slice 3b) -- a batch of collected metric samples
    # from the agent, stored into the OSS ``custom_metric_sample`` tenant table.
    CUSTOM_METRIC_SAMPLES = "custom_metric_samples"
    HOST_METRICS = "host_metrics"
    TIME_STATUS_UPDATE = "time_status_update"
    # Package manager health + reboot safety on its own (2026-11-19).
    PACKAGE_MANAGER_HEALTH = "package_manager_health"
    HARDWARE_HEALTH_UPDATE = "hardware_health_update"
    # ROADMAP 24.4 -- what the compliance checks read (sshd -T, sysctls...).
    COMPLIANCE_EVIDENCE_UPDATE = "compliance_evidence_update"
    # Phase 24 -- restate backups: a job's outcome, and its live progress.
    BACKUP_RESULT = "backup_result"
    BACKUP_PROGRESS = "backup_progress"
    # A storage host's audit outside any job: at agent start, daily, and on
    # Request Host Data (the agent's backup/storage_reaudit.py).
    BACKUP_STORAGE_AUDIT = "backup_storage_audit"
    # 24.12 iCloud Photos to local: a cloud job's outcome and live progress
    # (from the backup target's storage host).
    CLOUD_BACKUP_RESULT = "cloud_backup_result"
    CLOUD_BACKUP_PROGRESS = "cloud_backup_progress"
    # 27.3 the off-site cloud copy (S3 Glacier Deep Archive), from the
    # storage host: a run's outcome and live progress.
    OFFSITE_CLOUD_RESULT = "offsite_cloud_result"
    OFFSITE_CLOUD_PROGRESS = "offsite_cloud_progress"
    # 27.8 old kernels and unneeded packages: a plan's or an apply's outcome.
    PACKAGE_CLEANUP_RESULT = "package_cleanup_result"
    NETWORK_DISCOVERY_REPORT = "network_discovery_report"
    HOSTNAME_CHANGED = "hostname_changed"
    # Agent reports completion of a server-initiated package install/uninstall.
    # Replaces the legacy ``POST /agent/installation-complete`` HTTP path so the
    # report is queued + delivered through the standard inbound pipeline.
    INSTALLATION_COMPLETE = "installation_complete"

    # Generic deployment responses
    FILE_DEPLOYMENT_RESULT = "file_deployment_result"
    COMMAND_SEQUENCE_PROGRESS = "command_sequence_progress"
    COMMAND_SEQUENCE_RESULT = "command_sequence_result"

    # Child Host / Virtualization responses
    VIRTUALIZATION_SUPPORT_UPDATE = "virtualization_support_update"
    CHILD_HOST_LIST_UPDATE = "child_host_list_update"
    CHILD_HOST_CREATED = "child_host_created"
    CHILD_HOST_CREATION_PROGRESS = "child_host_creation_progress"
    CHILD_HOST_CREATION_FAILED = "child_host_creation_failed"
    CHILD_HOST_DELETED = "child_host_deleted"
    CHILD_HOST_STARTED = "child_host_started"
    CHILD_HOST_STOPPED = "child_host_stopped"
    CHILD_HOST_RESTARTED = "child_host_restarted"
    CHILD_HOST_STATUS_UPDATE = "child_host_status_update"
    LXD_INITIALIZED = "lxd_initialized"
    LXD_INITIALIZATION_FAILED = "lxd_initialization_failed"
    VMM_INITIALIZED = "vmm_initialized"
    VMM_INITIALIZATION_FAILED = "vmm_initialization_failed"
    KVM_INITIALIZED = "kvm_initialized"
    KVM_INITIALIZATION_FAILED = "kvm_initialization_failed"
    KVM_MODULES_ENABLED = "kvm_modules_enabled"
    KVM_MODULES_ENABLE_FAILED = "kvm_modules_enable_failed"
    KVM_MODULES_DISABLED = "kvm_modules_disabled"
    KVM_MODULES_DISABLE_FAILED = "kvm_modules_disable_failed"
    BHYVE_INITIALIZED = "bhyve_initialized"
    BHYVE_INITIALIZATION_FAILED = "bhyve_initialization_failed"

    # Server -> Agent messages
    COMMAND = "command"
    UPDATE_REQUEST = "update_request"
    PING = "ping"
    SHUTDOWN = "shutdown"
    HOST_APPROVED = "host_approved"
    # Phase 8.5 -- fleet-wide broadcast.  Server fans out one message
    # to every connected agent (or every agent matching a tag).
    BROADCAST = "broadcast"
    # Configuration push -- operator-initiated agent-config update.
    # Always enqueued (never sent directly via connection_manager) so
    # offline agents receive it on reconnect.
    CONFIG_UPDATE = "config_update"
    # Phase 13.3 -- DB-stored logging configuration pushed to agents (plaintext;
    # non-sensitive).  Enqueued OUTBOUND so connected agents apply it live and
    # offline agents pick it up on reconnect.
    LOGGING_CONFIG_UPDATE = "logging_config_update"


class CommandType(str, Enum):
    """Types of commands that can be sent to agents."""

    EXECUTE_SHELL = "execute_shell"
    INSTALL_PACKAGE = "install_package"
    UPDATE_SYSTEM = "update_system"
    APPLY_UPDATES = "apply_updates"
    RESTART_SERVICE = "restart_service"
    GET_SYSTEM_INFO = "get_system_info"
    GET_INSTALLED_PACKAGES = "get_installed_packages"
    GET_AVAILABLE_UPDATES = "get_available_updates"
    REBOOT_SYSTEM = "reboot_system"
    EXECUTE_SCRIPT = "execute_script"
    # Phase 20.1 -- desired-state config profiles.  Its own command rather than
    # a flavour of APPLY_DEPLOYMENT_PLAN: a plan is an imperative list of
    # packages/files/commands, while a profile is handed whole to an external
    # engine (ansible-playbook / dsc.exe) that owns the convergence logic and
    # reports per-task idempotency back.  Folding them together would mean the
    # agent guessing which shape it received.
    APPLY_CONFIG_PROFILE = "apply_config_profile"
    # Phase 21.6 S2: turn passive network discovery on/off on an agent.
    CONFIGURE_NETWORK_DISCOVERY = "configure_network_discovery"
    # Phase 21.6 S4: one operator-requested active sweep of an on-link network.
    RUN_NETWORK_SWEEP = "run_network_sweep"
    # Phase 21.1 S4 -- run a query pack against the host's fact tables.
    RUN_QUERY_PACK = "run_query_pack"
    # Phase 21.3: malware scanning with the host's ClamAV.
    RUN_MALWARE_SCAN = "run_malware_scan"
    QUARANTINE_FILE = "quarantine_file"
    RESTORE_FILE = "restore_file"
    # Phase 23.3 S5: step the host's clock through its own time service.
    RESYNC_CLOCK = "resync_clock"
    # Compliance: send fresh evidence now, so Run scan judges the host as it is.
    COLLECT_COMPLIANCE_EVIDENCE = "collect_compliance_evidence"
    # Phase 24: restate backups.  backup_configure installs a policy's job
    # files on the host (or the storage host); backup_run runs one of them;
    # backup_restore restores into the agent's staging directory.
    BACKUP_CONFIGURE = "backup_configure"
    BACKUP_RUN = "backup_run"
    BACKUP_RESTORE = "backup_restore"
    # "Equip for backup": the agent installs restate (Ubuntu PPA, FreeBSD
    # release package) -- it decides how; the server only asks.
    EQUIP_BACKUP = "equip_backup"
    REPAIR_PACKAGE_MANAGER = "repair_package_manager"
    # Can the host reach its backup storage (a TLS connection to the target's
    # restate-proxy)?  Only its address, port and trust are sent.
    CHECK_BACKUP_STORAGE = "check_backup_storage"
    # 24.12 iCloud Photos to local, on the storage host only: enable it
    # (install icloudpd, prepare the cloud root), and run an account's job
    # (connect, download, reconcile, libraries), and remove an account's
    # sign-in (and, when asked, its photos).
    CLOUD_BACKUP_ENABLE = "cloud_backup_enable"
    CLOUD_BACKUP_RUN = "cloud_backup_run"
    CLOUD_BACKUP_REMOVE = "cloud_backup_remove"
    # 27.5 more of iCloud: Drive by rclone and Contacts / Calendars by
    # vdirsyncer on the storage host, Notes exported on a managed Mac.
    CLOUD_DRIVE_RUN = "cloud_drive_run"
    CLOUD_DAV_RUN = "cloud_dav_run"
    CLOUD_NOTES_EXPORT = "cloud_notes_export"
    # Notes from iCloud itself by pyicloud (reads only), on the storage host.
    CLOUD_NOTES_RUN = "cloud_notes_run"
    # 27.3 the off-site cloud copy on the storage host: check, upload, restore.
    OFFSITE_CLOUD_RUN = "offsite_cloud_run"
    CHECK_REBOOT_STATUS = "check_reboot_status"
    COLLECT_DIAGNOSTICS = "collect_diagnostics"
    # Ask the agent for a fresh capability report (Phase 24: after restate is
    # installed, so a host stops reading "not equipped" without a restart).
    GET_CAPABILITIES = "get_capabilities"
    COLLECT_CERTIFICATES = "collect_certificates"
    # Phase 13.3 -- process management.
    COLLECT_PROCESSES = "collect_processes"
    KILL_PROCESS = "kill_process"
    # NOTE: The legacy DEPLOY_ANTIVIRUS / ENABLE_ANTIVIRUS / DISABLE_ANTIVIRUS /
    # REMOVE_ANTIVIRUS / DEPLOY_FIREWALL / ENABLE_FIREWALL / DISABLE_FIREWALL /
    # RESTART_FIREWALL / APPLY_FIREWALL_ROLES / REMOVE_FIREWALL_PORTS commands
    # were removed when Phase 3 shipped -- the open-source server now builds
    # a declarative plan via backend/services/{firewall,av}_plan_builder.py
    # and dispatches it via APPLY_DEPLOYMENT_PLAN. Pro+ licensees get the
    # richer Cython engines but use the same handler on the agent.
    ATTACH_TO_GRAYLOG = "attach_to_graylog"
    ENABLE_PACKAGE_MANAGER = "enable_package_manager"
    CREATE_HOST_USER = "create_host_user"
    CREATE_HOST_GROUP = "create_host_group"
    DELETE_HOST_USER = "delete_host_user"
    DELETE_HOST_GROUP = "delete_host_group"
    REFRESH_USER_ACCESS = "refresh_user_access"
    CHANGE_HOSTNAME = "change_hostname"
    UPDATE_AGENT = "update_agent"
    UPDATE_CHILD_AGENT = "update_child_agent"

    # Generic deployment commands
    DEPLOY_FILES = "deploy_files"
    # Trust deployed CA anchors with the agent's own OS command (28.2): the
    # secrets engine sends it, instead of shell steps, to agents that
    # advertise it, so it works with the host's script execution off.
    REFRESH_CA_TRUST = "refresh_ca_trust"
    EXECUTE_COMMAND_SEQUENCE = "execute_command_sequence"
    APPLY_DEPLOYMENT_PLAN = "apply_deployment_plan"
    # A swap file so ClamAV clears its memory floor (av_swap).
    ENSURE_SWAP = "ensure_swap"
    REMOVE_SWAP = "remove_swap"

    # Child Host / Virtualization Commands
    CHECK_VIRTUALIZATION_SUPPORT = "check_virtualization_support"
    CREATE_CHILD_HOST = "create_child_host"
    DELETE_CHILD_HOST = "delete_child_host"
    START_CHILD_HOST = "start_child_host"
    STOP_CHILD_HOST = "stop_child_host"
    RESTART_CHILD_HOST = "restart_child_host"
    LIST_CHILD_HOSTS = "list_child_hosts"
    CHILD_HOST_STATUS = "child_host_status"
    INITIALIZE_LXD = "initialize_lxd"
    INITIALIZE_VMM = "initialize_vmm"
    INITIALIZE_KVM = "initialize_kvm"
    INITIALIZE_BHYVE = "initialize_bhyve"
    ENABLE_KVM_MODULES = "enable_kvm_modules"
    DISABLE_KVM_MODULES = "disable_kvm_modules"


class Message:
    """Base message class for all SysManage WebSocket messages."""

    def __init__(
        self,
        message_type: MessageType,
        data: Dict[str, Any] = None,
        message_id: str = None,
    ):
        self.message_type = message_type
        self.message_id = message_id or str(uuid.uuid4())
        self.timestamp = datetime.now(timezone.utc).isoformat()
        self.data = data or {}

    def to_dict(self) -> Dict[str, Any]:
        """Convert message to dictionary for JSON serialization."""
        return {
            "message_type": self.message_type,
            "message_id": self.message_id,
            "timestamp": self.timestamp,
            "data": self.data,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Message":
        """Create message from dictionary.

        A message with no ``data`` section carries its fields at the top
        level; those become the data.  Agents before 3.12.1.7 sent
        ``installation_complete`` and ``package_installation_status`` that
        way, and taking only ``data`` dropped every field -- each install
        from the Install dialog stayed "in progress" forever with
        "installation_complete ... missing request_id" in the log (found on a
        fresh install, 2026-11-05).
        """
        payload = data.get("data")
        if payload is None:
            payload = {
                k: v
                for k, v in data.items()
                if k not in ("message_type", "message_id", "timestamp")
            }
        message = cls(
            message_type=data.get("message_type"),
            data=payload,
            message_id=data.get("message_id"),
        )
        if "timestamp" in data:
            message.timestamp = data["timestamp"]
        return message


class SystemInfoMessage(Message):
    """Message containing agent system information."""

    def __init__(
        self,
        hostname: str,
        ipv4: str = None,
        ipv6: str = None,
        platform: str = None,
        **kwargs
    ):
        data = {
            "hostname": hostname,
            "ipv4": ipv4,
            "ipv6": ipv6,
            "platform": platform,
            **kwargs,
        }
        super().__init__(MessageType.SYSTEM_INFO, data)


class CommandMessage(Message):
    """Message containing a command to execute on an agent."""

    def __init__(
        self,
        command_type: CommandType,
        parameters: Dict[str, Any] = None,
        timeout: int = 300,
    ):
        data = {
            "command_type": command_type,
            "parameters": parameters or {},
            "timeout": timeout,
        }
        super().__init__(MessageType.COMMAND, data)


class CommandResultMessage(Message):
    """Message containing the result of a command execution."""

    def __init__(  # pylint: disable=too-many-positional-arguments
        self,
        command_id: str,
        success: bool,
        result: Any = None,
        error: str = None,
        exit_code: int = None,
        command_type: str = None,
    ):
        data = {
            "command_id": command_id,
            "success": success,
            "result": result,
            "error": error,
            "exit_code": exit_code,
        }
        # The agent names the command it answers; kept so a result's
        # recorders can say which command it was (28.3 lab, 2026-12-20: every
        # refusal by a host's command policy was recorded as "unknown").
        if command_type is not None:
            data["command_type"] = command_type
        super().__init__(MessageType.COMMAND_RESULT, data)


class HeartbeatMessage(Message):
    """Periodic heartbeat message from agent to server."""

    def __init__(
        self,
        agent_status: str = "healthy",
        system_load: float = None,
        memory_usage: float = None,
        is_privileged: bool = None,
        **kwargs
    ):
        data = {
            "agent_status": agent_status,
            "system_load": system_load,
            "memory_usage": memory_usage,
            "is_privileged": is_privileged,
            **kwargs,
        }
        super().__init__(MessageType.HEARTBEAT, data)


class ErrorMessage(Message):
    """Error message for communication issues."""

    def __init__(
        self, error_code: str, error_message: str, details: Dict[str, Any] = None
    ):
        # Store error info for custom to_dict method
        self._error_code = error_code
        self._error_message = error_message
        self._details = details or {}
        super().__init__(MessageType.ERROR, {})

    def to_dict(self) -> Dict[str, Any]:
        """
        Convert error message to dictionary for JSON serialization.

        Uses the standard error format expected by agents:
        - error_type: The error code/type
        - message: The human-readable error message
        - data: Additional details (empty dict if none)
        """
        return {
            "message_type": self.message_type,
            "error_type": self._error_code,
            "message": self._error_message,
            "data": self._details,
        }


class OSVersionUpdateMessage(Message):
    """Message containing OS version information from agent."""

    def __init__(  # pylint: disable=too-many-positional-arguments
        self,
        platform: str = None,
        platform_release: str = None,
        platform_version: str = None,
        architecture: str = None,
        processor: str = None,
        machine_architecture: str = None,
        python_version: str = None,
        os_info: Dict[str, Any] = None,
        **kwargs
    ):
        data = {
            "platform": platform,
            "platform_release": platform_release,
            "platform_version": platform_version,
            "architecture": architecture,
            "processor": processor,
            "machine_architecture": machine_architecture,
            "python_version": python_version,
            "os_info": os_info or {},
            **kwargs,
        }
        super().__init__(MessageType.OS_VERSION_UPDATE, data)


class HardwareUpdateMessage(Message):
    """Message containing hardware information from agent."""

    def __init__(  # pylint: disable=too-many-positional-arguments
        self,
        cpu_vendor: str = None,
        cpu_model: str = None,
        cpu_cores: int = None,
        cpu_threads: int = None,
        cpu_frequency_mhz: int = None,
        memory_total_mb: int = None,
        storage_details: str = None,
        network_details: str = None,
        hardware_details: str = None,
        **kwargs
    ):
        data = {
            "cpu_vendor": cpu_vendor,
            "cpu_model": cpu_model,
            "cpu_cores": cpu_cores,
            "cpu_threads": cpu_threads,
            "cpu_frequency_mhz": cpu_frequency_mhz,
            "memory_total_mb": memory_total_mb,
            "storage_details": storage_details,
            "network_details": network_details,
            "hardware_details": hardware_details,
            **kwargs,
        }
        super().__init__(MessageType.HARDWARE_UPDATE, data)


class UserAccessUpdateMessage(Message):
    """Message containing user access information from agent."""

    def __init__(  # pylint: disable=too-many-positional-arguments
        self,
        users: list = None,
        groups: list = None,
        platform: str = None,
        total_users: int = None,
        total_groups: int = None,
        system_users: int = None,
        regular_users: int = None,
        system_groups: int = None,
        regular_groups: int = None,
        **kwargs
    ):
        data = {
            "users": users or [],
            "groups": groups or [],
            "platform": platform,
            "total_users": total_users,
            "total_groups": total_groups,
            "system_users": system_users,
            "regular_users": regular_users,
            "system_groups": system_groups,
            "regular_groups": regular_groups,
            **kwargs,
        }
        super().__init__(MessageType.USER_ACCESS_UPDATE, data)


class SoftwareInventoryUpdateMessage(Message):
    """Message containing software inventory information from agent."""

    def __init__(
        self,
        software_packages: list = None,
        platform: str = None,
        total_packages: int = None,
        collection_timestamp: str = None,
        **kwargs
    ):
        data = {
            "software_packages": software_packages or [],
            "platform": platform,
            "total_packages": total_packages,
            "collection_timestamp": collection_timestamp,
            **kwargs,
        }
        super().__init__(MessageType.SOFTWARE_INVENTORY_UPDATE, data)


class HostApprovedMessage(Message):
    """Message sent from server to agent when host is approved."""

    def __init__(
        self,
        host_id: str,
        host_token: str = None,
        approval_status: str = "approved",
        certificate: str = None,
        **kwargs
    ):
        data = {
            "host_id": host_id,  # Keep for backward compatibility
            "host_token": host_token,  # New secure token
            "approval_status": approval_status,
            "certificate": certificate,
            **kwargs,
        }
        super().__init__(MessageType.HOST_APPROVED, data)


class ScriptExecutionResultMessage(Message):
    """Message sent from agent to server with script execution results."""

    def __init__(  # pylint: disable=too-many-positional-arguments
        self,
        script_id: str = None,
        execution_id: str = None,
        success: bool = True,
        exit_code: int = None,
        stdout: str = None,
        stderr: str = None,
        execution_time: float = None,
        shell_used: str = None,
        error: str = None,
        timeout: bool = False,
        hostname: str = None,
        **kwargs
    ):
        data = {
            "script_id": script_id,
            "execution_id": execution_id,
            "success": success,
            "exit_code": exit_code,
            "stdout": stdout,
            "stderr": stderr,
            "execution_time": execution_time,
            "shell_used": shell_used,
            "error": error,
            "timeout": timeout,
            "hostname": hostname,
            **kwargs,
        }
        super().__init__(MessageType.SCRIPT_EXECUTION_RESULT, data)


class DiagnosticCollectionResultMessage(Message):
    """Message sent from agent to server with diagnostic collection results."""

    def __init__(
        self,
        collection_id: str = None,
        success: bool = True,
        collection_size_bytes: int = None,
        files_collected: int = None,
        error: str = None,
        collection_time: float = None,
        hostname: str = None,
        **kwargs
    ):
        _diagnostic_fields = [
            "system_logs",
            "configuration_files",
            "network_info",
            "process_info",
            "disk_usage",
            "environment_variables",
            "agent_logs",
            "error_logs",
        ]
        data = {
            "collection_id": collection_id,
            "success": success,
            "collection_size_bytes": collection_size_bytes,
            "files_collected": files_collected,
            "error": error,
            "collection_time": collection_time,
            "hostname": hostname,
        }
        for field in _diagnostic_fields:
            data[field] = kwargs.pop(field, None)
        data.update(kwargs)
        super().__init__(MessageType.DIAGNOSTIC_COLLECTION_RESULT, data)


# Message factory for creating messages from raw data
def create_message(raw_data: Dict[str, Any]) -> Message:
    """Create appropriate message object from raw dictionary data, keeping
    the sender's ``message_id``: the server confirms and de-duplicates an
    agent's message by it (websocket/delivery_confirmation.py).  The typed
    constructors below each minted a new one."""
    message = _typed_message(raw_data)
    sent_id = raw_data.get("message_id")
    if isinstance(sent_id, str) and sent_id:
        message.message_id = sent_id
    return message


def _data_of(raw_data: Dict[str, Any]) -> Dict[str, Any]:
    """A message's ``data`` section, or {} when it is absent or not an
    object: an agent can send any JSON there (found by the fuzz suite,
    ROADMAP 28.7)."""
    data = raw_data.get("data")
    return data if isinstance(data, dict) else {}


def _extras(data: Dict[str, Any], named) -> Dict[str, Any]:
    """Every item of ``data`` whose key is not one of ``named``."""
    return {k: v for k, v in data.items() if k not in named}


def _error_message(raw_data: Dict[str, Any]) -> Message:
    """An ErrorMessage from either wire format."""
    # Handle both old format (data.error_code) and new format (error_type at top level)
    data = _data_of(raw_data)
    error_code = raw_data.get("error_type") or data.get("error_code", "")
    error_message = raw_data.get("message") or data.get("error_message", "")
    details = data.get("details") if data else _data_of(raw_data)
    return ErrorMessage(
        error_code=error_code,
        error_message=error_message,
        details=details if isinstance(details, dict) else {},
    )


def _typed_message(  # NOSONAR
    raw_data: Dict[str, Any],
) -> Message:
    message_type = raw_data.get("message_type")

    if message_type == MessageType.SYSTEM_INFO:
        data = _data_of(raw_data)
        hostname = data.get("hostname", "")
        return SystemInfoMessage(
            hostname=hostname,
            ipv4=data.get("ipv4"),
            ipv6=data.get("ipv6"),
            platform=data.get("platform"),
            **_extras(data, ["hostname", "ipv4", "ipv6", "platform"])
        )
    if message_type == MessageType.COMMAND:
        data = _data_of(raw_data)
        command_type = data.get("command_type", "")
        return CommandMessage(
            command_type=command_type,
            parameters=data.get("parameters", {}),
            timeout=data.get("timeout", 300),
        )
    if message_type == MessageType.COMMAND_RESULT:
        data = _data_of(raw_data)
        return CommandResultMessage(
            command_id=data.get("command_id", ""),
            success=data.get("success", False),
            result=data.get("result"),
            error=data.get("error"),
            exit_code=data.get("exit_code"),
            command_type=data.get("command_type"),
        )
    if message_type == MessageType.HEARTBEAT:
        data = _data_of(raw_data)
        return HeartbeatMessage(
            agent_status=data.get("agent_status", "healthy"),
            system_load=data.get("system_load"),
            memory_usage=data.get("memory_usage"),
            is_privileged=data.get("is_privileged"),
            **_extras(
                data, ["agent_status", "system_load", "memory_usage", "is_privileged"]
            )
        )
    if message_type == MessageType.ERROR:
        return _error_message(raw_data)
    if message_type == MessageType.OS_VERSION_UPDATE:
        data = _data_of(raw_data)
        return OSVersionUpdateMessage(
            platform=data.get("platform"),
            platform_release=data.get("platform_release"),
            platform_version=data.get("platform_version"),
            architecture=data.get("architecture"),
            processor=data.get("processor"),
            machine_architecture=data.get("machine_architecture"),
            python_version=data.get("python_version"),
            os_info=data.get("os_info"),
            **_extras(
                data,
                [
                    "platform",
                    "platform_release",
                    "platform_version",
                    "architecture",
                    "processor",
                    "machine_architecture",
                    "python_version",
                    "os_info",
                ],
            )
        )
    if message_type == MessageType.HARDWARE_UPDATE:
        data = _data_of(raw_data)
        return HardwareUpdateMessage(
            cpu_vendor=data.get("cpu_vendor"),
            cpu_model=data.get("cpu_model"),
            cpu_cores=data.get("cpu_cores"),
            cpu_threads=data.get("cpu_threads"),
            cpu_frequency_mhz=data.get("cpu_frequency_mhz"),
            memory_total_mb=data.get("memory_total_mb"),
            storage_details=data.get("storage_details"),
            network_details=data.get("network_details"),
            hardware_details=data.get("hardware_details"),
            **_extras(
                data,
                [
                    "cpu_vendor",
                    "cpu_model",
                    "cpu_cores",
                    "cpu_threads",
                    "cpu_frequency_mhz",
                    "memory_total_mb",
                    "storage_details",
                    "network_details",
                    "hardware_details",
                ],
            )
        )
    if message_type == MessageType.USER_ACCESS_UPDATE:
        data = _data_of(raw_data)
        return UserAccessUpdateMessage(
            users=data.get("users"),
            groups=data.get("groups"),
            platform=data.get("platform"),
            total_users=data.get("total_users"),
            total_groups=data.get("total_groups"),
            system_users=data.get("system_users"),
            regular_users=data.get("regular_users"),
            system_groups=data.get("system_groups"),
            regular_groups=data.get("regular_groups"),
            **_extras(
                data,
                [
                    "users",
                    "groups",
                    "platform",
                    "total_users",
                    "total_groups",
                    "system_users",
                    "regular_users",
                    "system_groups",
                    "regular_groups",
                ],
            )
        )
    if message_type == MessageType.SOFTWARE_INVENTORY_UPDATE:
        data = _data_of(raw_data)
        return SoftwareInventoryUpdateMessage(
            software_packages=data.get("software_packages"),
            platform=data.get("platform"),
            total_packages=data.get("total_packages"),
            collection_timestamp=data.get("collection_timestamp"),
            **_extras(
                data,
                [
                    "software_packages",
                    "platform",
                    "total_packages",
                    "collection_timestamp",
                ],
            )
        )
    if message_type == MessageType.HOST_APPROVED:
        data = _data_of(raw_data)
        return HostApprovedMessage(
            host_id=data.get("host_id"),
            approval_status=data.get("approval_status", "approved"),
            certificate=data.get("certificate"),
            **_extras(data, ["host_id", "approval_status", "certificate"])
        )
    if message_type == MessageType.SCRIPT_EXECUTION_RESULT:
        # Script execution results come with data at the top level, not under a 'data' field
        # Extract all fields except message_type, message_id, and timestamp
        script_data = _extras(raw_data, ["message_type", "message_id", "timestamp"])
        return ScriptExecutionResultMessage(
            script_id=script_data.get("script_id"),
            execution_id=script_data.get("execution_id"),
            success=script_data.get("success", True),
            exit_code=script_data.get("exit_code"),
            stdout=script_data.get("stdout"),
            stderr=script_data.get("stderr"),
            execution_time=script_data.get("execution_time"),
            shell_used=script_data.get("shell_used"),
            error=script_data.get("error"),
            timeout=script_data.get("timeout", False),
            hostname=script_data.get("hostname"),
            **_extras(
                script_data,
                [
                    "script_id",
                    "execution_id",
                    "success",
                    "exit_code",
                    "stdout",
                    "stderr",
                    "execution_time",
                    "shell_used",
                    "error",
                    "timeout",
                    "hostname",
                ],
            )
        )
    if message_type == MessageType.DIAGNOSTIC_COLLECTION_RESULT:
        data = _data_of(raw_data)
        return DiagnosticCollectionResultMessage(
            collection_id=data.get("collection_id"),
            success=data.get("success", True),
            system_logs=data.get("system_logs"),
            configuration_files=data.get("configuration_files"),
            network_info=data.get("network_info"),
            process_info=data.get("process_info"),
            disk_usage=data.get("disk_usage"),
            environment_variables=data.get("environment_variables"),
            agent_logs=data.get("agent_logs"),
            error_logs=data.get("error_logs"),
            collection_size_bytes=data.get("collection_size_bytes"),
            files_collected=data.get("files_collected"),
            error=data.get("error"),
            collection_time=data.get("collection_time"),
            hostname=data.get("hostname"),
            **_extras(
                data,
                [
                    "collection_id",
                    "success",
                    "system_logs",
                    "configuration_files",
                    "network_info",
                    "process_info",
                    "disk_usage",
                    "environment_variables",
                    "agent_logs",
                    "error_logs",
                    "collection_size_bytes",
                    "files_collected",
                    "error",
                    "collection_time",
                    "hostname",
                ],
            )
        )
    # Default fallback
    return Message.from_dict(raw_data)


def create_command_message(
    command_type: str, parameters: Dict[str, Any] = None
) -> Dict[str, Any]:
    """Create a command message dictionary for sending to agents."""
    message = CommandMessage(command_type=command_type, parameters=parameters or {})
    return message.to_dict()


def create_host_approved_message(
    host_id: str,
    host_token: str = None,
    approval_status: str = "approved",
    certificate: str = None,
) -> Dict[str, Any]:
    """Create a host approved message dictionary for sending to agents."""
    message = HostApprovedMessage(
        host_id=host_id,
        host_token=host_token,
        approval_status=approval_status,
        certificate=certificate,
    )
    return message.to_dict()
