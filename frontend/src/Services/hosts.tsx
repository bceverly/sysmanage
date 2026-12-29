import type { AgentCapabilityReport } from '../Components/HostDetail/HostCapabilitiesCard';
// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import { AxiosError } from 'axios'

import api from './api'
import type { OsFamily } from '../utils/osFamily';
import type { WindowsInsiderInfo } from '../Components/WindowsInsiderBadge';

type SuccessResponse = {
    result: boolean;
}

type DiagnosticReport = {
    id: string;
    collection_id: string;
    status: string;
    requested_by: string;
    requested_at: string;
    started_at: string | null;
    completed_at: string | null;
    collection_size_bytes: number | null;
    files_collected: number | null;
    error_message: string | null;
    system_logs?: string | object;
    configuration_files?: string | object;
    process_list?: string | object;
    system_information?: string | object;
}

type DiagnosticDetailResponse = {
    id: string;
    host_id: string;
    collection_id: string;
    status: string;
    requested_by: string;
    requested_at: string;
    started_at: string | null;
    completed_at: string | null;
    collection_size_bytes: number | null;
    files_collected: number | null;
    error_message: string | null;
    diagnostic_data: {
        system_logs: unknown;
        configuration_files: unknown;
        network_info: unknown;
        process_info: unknown;
        disk_usage: unknown;
        environment_variables: unknown;
        agent_logs: unknown;
        error_logs: unknown;
    };
}

type SysManageHost = {
    // Commands a maintenance window is holding for this host.
    held_commands?: number;
    id: string;
    active: boolean;
    fqdn: string;
    ipv4: string;
    ipv6: string;
    status: string;
    approval_status: string;
    last_access: string;
    // OS Version fields
    platform?: string;
    platform_release?: string;
    platform_version?: string;
    machine_architecture?: string;
    processor?: string;
    os_details?: string;
    // The server's resolved OS (backend/services/os_family.py, ROADMAP 28.16).
    os_family?: OsFamily | null;
    // Windows Insider program (preview builds), from the agent's registry facts.
    windows_insider?: WindowsInsiderInfo | null;
    os_version_updated_at?: string;
    // Certificate fields
    client_certificate?: string;
    certificate_serial?: string;
    certificate_issued_at?: string;
    // Hardware inventory fields
    cpu_vendor?: string;
    cpu_model?: string;
    cpu_cores?: number;
    cpu_threads?: number;
    cpu_frequency_mhz?: number;
    memory_total_mb?: number;
    /** Swap, counted with memory against the antivirus memory floor. */
    swap_total_mb?: number | null;
    storage_details?: string;
    network_details?: string;
    hardware_details?: string;
    hardware_updated_at?: string;
    // Software inventory fields
    software_updated_at?: string;
    // User access data timestamp
    user_access_updated_at?: string;
    // Update management fields
    reboot_required?: boolean;
    // Why ("Kernel X is installed; Y is running") and, on one host's page,
    // whether Livepatch lets the reboot wait (2026-12-01).
    reboot_required_reason?: string | null;
    livepatch?: { patch_state?: string | null; check_state?: string | null; kernel?: string | null } | null;
    reboot_required_updated_at?: string;
    /** A reboot the agent holds until a backup job finishes (2026-12-20). */
    reboot_deferred?: RebootDeferral | null;
    /** Package manager needs repair (2026-11-13): an interrupted dpkg, broken
     *  dependencies -- every update fails until it is fixed. */
    package_manager_needs_repair?: boolean;
    package_manager_repair_reason?: string | null;
    package_manager_repairable?: boolean;
    /** The last Ubuntu Pro attach failed (2026-12-28): when, and the agent's
     *  error.  Retried automatically once a day; cleared once attached. */
    ubuntu_pro_attach_failed_at?: string | null;
    ubuntu_pro_attach_error?: string | null;
    /** Not safe to reboot (2026-11-19): a kernel / initramfs package is part
     *  way installed, or a kernel has no initramfs -- it may not boot. */
    reboot_unsafe?: boolean;
    reboot_unsafe_reason?: string | null;
    /** The fullest local filesystem (2026-11-20): how full, which mount and
     *  how much is left (the last two only from agents that report sizes). */
    disk_used_percent?: number | null;
    disk_fullest_mount?: string | null;
    disk_available_bytes?: number | null;
    disk_checked_at?: string | null;
    disk_nearly_full?: boolean;
    // A reboot stops at a disk passphrase prompt (2026-12-01).
    boot_unlock_required?: boolean | null;
    boot_unlock_method?: string | null;
    // A filesystem under the agent's update floor: updates are refused.
    disk_update_blocked?: boolean;
    disk_update_short?: { mount: string; free: number | null; need: number | null } | null;
    /** Agent lost during its own upgrade (2026-11-15): down, and silent since
     *  an update that included the agent's own package was sent to it. */
    agent_lost_in_self_update?: boolean;
    agent_self_update_dispatched_at?: string | null;
    agent_self_update_package_manager?: string | null;
    // Diagnostics request tracking fields
    diagnostics_requested_at?: string;
    diagnostics_request_status?: string;
    // Agent privilege status
    is_agent_privileged?: boolean;
    // Agent version
    agent_version?: string;
    // Why the server refuses this host's agent for its client certificate
    // (wrong_host, untrusted, revoked, expired, required), and when it was
    // last recorded; null once a connection is accepted.
    certificate_refused_reason?: string | null;
    certificate_refused_at?: string | null;
    // Post-quantum (28.18): the key exchange the agent's connection negotiated.
    tls_status?: 'post_quantum' | 'classical' | 'unknown';
    tls_group?: string | null;
    // The post-quantum agent channel as the server observed it (28.23).
    pq_channel?: 'authenticated' | 'none' | null;
    tls_library?: string | null;
    // Phase 19 agent capability advertisement.  `limited` is THREE-valued:
    // null means the agent never advertised, which is not the same as full.
    agent_capabilities?: AgentCapabilityReport | null;
    agent_capabilities_limited?: boolean | null;
    agent_capabilities_updated_at?: string | null;
    // Script execution status
    script_execution_enabled?: boolean;
    // The agent runs only approved scripts (its require_approval setting)
    script_approval_required?: boolean;
    // Enabled shells for script execution
    enabled_shells?: string;
    // Tags
    tags?: Array<{id: string, name: string, description?: string}>;
    // Update status fields
    security_updates_count?: number;
    system_updates_count?: number;
    total_updates_count?: number;
    os_upgrades_count?: number;
    // Parent host ID for child hosts (WSL, VMs, containers)
    parent_host_id?: string;
    // Virtualization support (for hosts that can be parents)
    virtualization_types?: string;  // JSON string like '["wsl"]' or '["lxd"]'
    virtualization_capabilities?: string;  // JSON string with detailed capabilities
    // Timezone
    timezone?: string;
    // The address the server sees the agent connect from + GeoLite2 resolution
    public_ip?: string | null;
    public_ip_resolved_at?: string | null;
    geo_country_code?: string | null;
    geo_subdivision_code?: string | null;
    geo_city?: string | null;
    geo_latitude?: number | null;
    geo_longitude?: number | null;
    // Phase 17.3: image-mode host management (bootc / rpm-ostree)
    is_image_mode?: boolean;
    image_backend?: 'bootc' | 'rpm-ostree';
    booted_image_ref?: string;
    booted_image_digest?: string;
    staged_image_ref?: string;
    staged_image_digest?: string;
    rollback_available?: boolean;
    image_mode_updated_at?: string;
    // Phase 23.2: the machine (hardware) under this OS, and its asset tag.
    // Every OS on a multi-boot machine shares both.
    machine_id?: string | null;
    asset_tag?: string | null;
}

type StorageDevice = {
    id: string;
    name?: string;
    device_path?: string;
    mount_point?: string;
    file_system?: string;
    device_type?: string;
    capacity_bytes?: number;
    used_bytes?: number;
    available_bytes?: number;
    is_physical?: boolean;
    created_at?: string;
    updated_at?: string;
}

type NetworkInterface = {
    id: string;
    name?: string;
    interface_type?: string;
    hardware_type?: string;
    mac_address?: string;
    ipv4_address?: string;
    ipv6_address?: string;
    subnet_mask?: string;
    is_active: boolean;
    speed_mbps?: number;
    created_at?: string;
    updated_at?: string;
}

type UserAccount = {
    id: string;
    username: string;
    uid?: number;
    security_id?: string;  // Windows SID string
    home_directory?: string;
    shell?: string;
    is_system_user: boolean;
    groups: string[];
    created_at?: string;
    updated_at?: string;
}

type UserGroup = {
    id: string;
    group_name: string;
    gid?: number;
    security_id?: string;  // Windows SID string
    is_system_group: boolean;
    users: string[];
    created_at?: string;
    updated_at?: string;
}

type SoftwarePackage = {
    id: string;
    package_name: string;
    version?: string;
    description?: string;
    package_manager: string;
    source?: string;
    architecture?: string;
    size_bytes?: number;
    install_date?: string;
    vendor?: string;
    category?: string;
    license_type?: string;
    bundle_id?: string;
    app_store_id?: string;
    installation_path?: string;
    is_system_package: boolean;
    is_user_installed: boolean;
    created_at?: string;
    updated_at?: string;
    software_updated_at?: string;
}

type PaginationInfo = {
    page: number;
    page_size: number;
    total_items: number;
    total_pages: number;
    has_next: boolean;
    has_prev: boolean;
}

type PaginatedSoftwareResponse = {
    items: SoftwarePackage[];
    pagination: PaginationInfo;
}

function processError(error: AxiosError) {
    // Error situation
    if (error.response) {
        // Error response returned by server
        console.log('Error returned by server: ' + error);
    } else if (error.request) {
        // Error was in the request, no response sent by server
        console.log('Error - no response from server: ' + error);
    } else {
        // Some other error
        console.log('Unknown error: ' + error);
    }
}

const doDeleteHost = async (id: string) => {
    let successResponse = {} as SuccessResponse;

    await api.delete<SuccessResponse>("/api/v1/host/" + id)
    .then((response) => {
        // No error - process response
        successResponse = response.data;
        return successResponse;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return successResponse;
};

const doGetHostByID = async (id: string) => {
    let result = {} as SysManageHost;

    await api.get<SysManageHost>("/api/v1/host/" + id)
    .then((response) => {
        // No error - process response
        result = response.data;
        return result;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doGetHosts = async (): Promise<SysManageHost[]> => {
    let results = [] as SysManageHost[];

    await api.get<SysManageHost[]>("/api/v1/hosts")
    .then((response) => {
        // No error - process response
        results = response.data;
        return response;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return results;
};

/** The dashboard's host counts, counted by the server (Phase 22.7). */
export interface HostsSummary {
    total: number;
    approved: number;
    approved_up: number;
    approved_down: number;
    reboot_required: number;
    /** Approved hosts whose package manager needs repair, or that are not
     *  safe to reboot, counted and the first few named (2026-11-19). */
    package_manager_repair?: number;
    reboot_unsafe?: number;
    repair_hosts?: SysManageHost[];
    /** Hosts whose fullest disk is nearly full, and the fullest named. */
    disk_nearly_full?: number;
    disk_hosts?: SysManageHost[];
}

const doGetHostsSummary = (): Promise<HostsSummary> =>
    api.get<HostsSummary>("/api/v1/hosts/summary")
    .then((response) => response.data)
    .catch((error) => {
        processError(error);
        throw error;
    });

const doApproveHost = async (id: string) => {
    let result = {} as SysManageHost;

    await api.put<SysManageHost>("/api/v1/host/" + id + "/approve")
    .then((response) => {
        // No error - process response
        result = response.data;
        return response;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doRefreshHostData = async (id: string) => {
    let result = {} as SuccessResponse;

    await api.post<SuccessResponse>("/api/v1/host/" + id + "/request-os-update")
    .then((response) => {
        // No error - process response
        result = response.data;
        return response;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doRefreshHardwareData = async (id: string) => {
    let result = {} as SuccessResponse;

    await api.post<SuccessResponse>("/api/v1/host/" + id + "/request-hardware-update")
    .then((response) => {
        // No error - process response
        result = response.data;
        return response;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doRefreshUpdatesCheck = async (id: string) => {
    let result = {} as SuccessResponse;

    await api.post<SuccessResponse>("/api/v1/host/" + id + "/request-updates-check")
    .then((response) => {
        // No error - process response
        result = response.data;
        return response;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doRefreshAllHostData = async (id: string) => {
    // Request OS, hardware updates, updates check, and system info (includes antivirus status)
    const promises = [
        doRefreshHostData(id),
        doRefreshHardwareData(id),
        doRefreshUpdatesCheck(id),
        doRequestSystemInfo(id)
    ];

    await Promise.all(promises);
    return { result: true } as SuccessResponse;
};

const doGetHostStorage = async (id: string): Promise<StorageDevice[]> => {
    let result: StorageDevice[] = [];

    await api.get<StorageDevice[]>("/api/v1/host/" + id + "/storage")
    .then((response) => {
        // No error - process response
        result = response.data;
        return response;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doGetHostNetwork = async (id: string): Promise<NetworkInterface[]> => {
    let result: NetworkInterface[] = [];

    await api.get<NetworkInterface[]>("/api/v1/host/" + id + "/network")
    .then((response) => {
        // No error - process response
        result = response.data;
        return response;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doGetHostUsers = async (id: string): Promise<UserAccount[]> => {
    let result: UserAccount[] = [];

    await api.get<UserAccount[]>("/api/v1/host/" + id + "/users")
    .then((response) => {
        // No error - process response
        result = response.data;
        return response;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doGetHostGroups = async (id: string): Promise<UserGroup[]> => {
    let result: UserGroup[] = [];

    await api.get<UserGroup[]>("/api/v1/host/" + id + "/groups")
    .then((response) => {
        // No error - process response
        result = response.data;
        return response;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doRefreshUserAccessData = async (id: string) => {
    let result = {} as SuccessResponse;

    await api.post<SuccessResponse>("/api/v1/host/" + id + "/request-user-access-update")
    .then((response) => {
        // No error - process response
        result = response.data;
        return response;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doRequestSystemInfo = async (id: string) => {
    let result = {} as SuccessResponse;

    await api.post<SuccessResponse>("/api/v1/host/" + id + "/request-system-info")
    .then((response) => {
        // No error - process response
        result = response.data;
        return response;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doGetHostSoftware = async (
    id: string,
    page: number = 1,
    pageSize: number = 100,
    search?: string
): Promise<PaginatedSoftwareResponse> => {
    let result = { items: [], pagination: { page: 1, page_size: 100, total_items: 0, total_pages: 0, has_next: false, has_prev: false } } as PaginatedSoftwareResponse;

    const params = new URLSearchParams({
        page: page.toString(),
        page_size: pageSize.toString()
    });

    if (search) {
        params.append('search', search);
    }

    await api.get("/api/v1/host/" + id + "/software?" + params.toString())
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doRefreshSoftwareData = async (id: string) => {
    let result = {} as SuccessResponse;

    await api.post("/api/v1/host/refresh/software/" + id)
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doGetHostDiagnostics = async (id: string) => {
    let result = [] as DiagnosticReport[];
    
    await api.get("/api/v1/host/" + id + "/diagnostics")
    .then((response) => {
        // The API returns {host_id: string, diagnostics: array}
        // Extract the diagnostics array from the response
        result = response.data.diagnostics || [];
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doRequestHostDiagnostics = async (id: string) => {
    let result = {} as SuccessResponse;
    
    await api.post("/api/v1/host/" + id + "/collect-diagnostics")
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doGetDiagnosticDetail = async (diagnosticId: string) => {
    let result = {} as DiagnosticDetailResponse;
    
    await api.get("/api/v1/diagnostic/" + diagnosticId)
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doDeleteDiagnostic = async (diagnosticId: string) => {
    let result = {} as SuccessResponse;
    
    await api.delete("/api/v1/diagnostic/" + diagnosticId)
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

// ``force``: "Reboot now anyway" -- without waiting for a running backup
// job, which the agent otherwise lets finish first (2026-12-20).
/** What a host's agent holds back for a running backup job, and on what. */
export interface RebootDeferral {
    kind: 'reboot' | 'release_upgrade' | 'os_upgrade';
    since: string | null;
    deadline: string | null;
    jobs: number;
    job: {
        action: string | null;
        started_at: string | null;
        phase: string | null;
        paths: number | null;
        read_bytes: number | null;
        total_bytes: number | null;
        percent: number | null;
    } | null;
}

const doGetRebootDeferral = async (hostId: string): Promise<RebootDeferral | null> => {
    const response = await api.get(`/api/v1/host/${hostId}/reboot-deferral`);
    return (response.data?.reboot_deferred as RebootDeferral | null) ?? null;
};

const doRebootHost = async (hostId: string, force = false) => {
    let result = {} as SuccessResponse;
    
    const url = "/api/v1/host/reboot/" + hostId;
    await (force ? api.post(url, null, { params: { force: true } }) : api.post(url))
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

// Phase 22.0 / 28.4: issue a one-time re-enroll code for a host whose agent
// lost its credential.  The code is shown once; the agent presents it as
// security.reenroll_code and gets a new credential.
export interface ReenrollCode {
    reenroll_code: string;
    expires_at: string;
}

const doReenrollHost = async (hostId: string) => {
    const response = await api.post("/api/v1/host/" + hostId + "/reenroll");
    return response.data as { result: boolean; approval_status: string } & ReenrollCode;
};

const doShutdownHost = async (hostId: string) => {
    let result = {} as SuccessResponse;

    await api.post("/api/v1/host/shutdown/" + hostId)
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doUpdateAgent = async (hostId: string) => {
    let result = {} as SuccessResponse;

    await api.post("/api/v1/host/update-agent/" + hostId)
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

export interface PackageManagerRepairResult {
    requested: number;
    started: number;
    skipped: { host_id: string; fqdn: string | null; reason: string }[];
}

/** "Repair Package Manager" on the checked hosts: those that need a repair
 *  their agent can make are asked to; the rest come back with why not. */
const doRepairPackageManagers = async (hostIds: string[]): Promise<PackageManagerRepairResult> => {
    let result = {} as PackageManagerRepairResult;
    await api.post("/api/v1/hosts/repair-package-manager", { host_ids: hostIds })
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doRequestPackages = async (hostId: string) => {
    let result = {} as SuccessResponse;

    await api.post("/api/v1/host/" + hostId + "/request-packages")
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doGetHostUbuntuPro = async (hostId: string) => {
    let result = {} as UbuntuProInfo;

    await api.get("/api/v1/host/" + hostId + "/ubuntu-pro")
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doAttachUbuntuPro = async (hostId: string, token: string) => {
    let result = {} as SuccessResponse;

    await api.post("/api/v1/host/" + hostId + "/ubuntu-pro/attach", {
        token: token
    })
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doDetachUbuntuPro = async (hostId: string) => {
    let result = {} as SuccessResponse;

    await api.post("/api/v1/host/" + hostId + "/ubuntu-pro/detach")
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doEnableUbuntuProService = async (hostId: string, service: string) => {
    let result = {} as SuccessResponse;

    await api.post("/api/v1/host/" + hostId + "/ubuntu-pro/service/enable", {
        service: service
    })
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doDisableUbuntuProService = async (hostId: string, service: string) => {
    let result = {} as SuccessResponse;

    await api.post("/api/v1/host/" + hostId + "/ubuntu-pro/service/disable", {
        service: service
    })
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

type RebootPreCheckResponse = {
    has_running_children: boolean;
    running_children: Array<{
        id: string;
        child_name: string;
        child_type: string;
        status: string;
    }>;
    running_count: number;
    total_children: number;
    has_container_engine: boolean;
}

type OrchestratedRebootResponse = {
    orchestration_id: string;
    status: string;
    child_count: number;
}

type RebootOrchestrationStatus = {
    orchestration_id: string;
    parent_host_id: string;
    status: string;
    child_hosts_snapshot: Array<{
        id: string;
        child_name: string;
        child_type: string;
        pre_reboot_status: string;
    }>;
    child_hosts_restart_status: Array<{
        id: string;
        child_name: string;
        restart_status: string;
        error: string | null;
    }> | null;
    shutdown_timeout_seconds: number;
    initiated_by: string;
    initiated_at: string | null;
    shutdown_completed_at: string | null;
    reboot_issued_at: string | null;
    agent_reconnected_at: string | null;
    restart_completed_at: string | null;
    error_message: string | null;
}

const doRebootPreCheck = async (hostId: string): Promise<RebootPreCheckResponse> => {
    let result = {} as RebootPreCheckResponse;

    await api.get<RebootPreCheckResponse>("/api/v1/host/" + hostId + "/reboot/pre-check")
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doOrchestratedReboot = async (hostId: string): Promise<OrchestratedRebootResponse> => {
    let result = {} as OrchestratedRebootResponse;

    await api.post<OrchestratedRebootResponse>("/api/v1/host/" + hostId + "/reboot/orchestrated")
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const getRebootOrchestrationStatus = async (hostId: string, orchestrationId: string): Promise<RebootOrchestrationStatus> => {
    let result = {} as RebootOrchestrationStatus;

    await api.get<RebootOrchestrationStatus>("/api/v1/host/" + hostId + "/reboot/orchestration/" + orchestrationId)
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

const doChangeHostname = async (hostId: string, newHostname: string) => {
    let result = {} as SuccessResponse;

    await api.post("/api/v1/host/" + hostId + "/change-hostname", {
        new_hostname: newHostname
    })
    .then((response) => {
        result = response.data;
    })
    .catch((error) => {
        processError(error);
        throw error;
    });
    return result;
};

type UbuntuProService = {
    name: string;
    description: string;
    available: boolean;
    status: string;
    entitled: boolean;
}

type UbuntuProLivepatch = {
    enabled: boolean;
    client_version: string | null;
    patch_state: string | null;
    check_state: string | null;
    patch_version: string | null;
    kernel: string | null;
    last_check: string | null;
    fixes: string[];
}

type UbuntuProInfo = {
    available: boolean;
    attached: boolean;
    version: string | null;
    expires: string | null;
    account_name: string | null;
    contract_name: string | null;
    tech_support_level: string | null;
    services: UbuntuProService[];
    livepatch?: UbuntuProLivepatch | null;
    ubuntu_pro_attach_failed_at?: string | null;
    ubuntu_pro_attach_error?: string | null;
}

export type { SuccessResponse, SysManageHost, StorageDevice, NetworkInterface, UserAccount, UserGroup, SoftwarePackage, PaginatedSoftwareResponse, PaginationInfo, DiagnosticReport, DiagnosticDetailResponse, UbuntuProInfo, UbuntuProService, UbuntuProLivepatch, RebootPreCheckResponse, OrchestratedRebootResponse, RebootOrchestrationStatus };
export { doDeleteHost, doGetHostByID, doGetHosts, doGetHostsSummary, doApproveHost, doRefreshHostData, doRefreshHardwareData, doRefreshUpdatesCheck, doRefreshAllHostData, doGetHostStorage, doGetHostNetwork, doGetHostUsers, doGetHostGroups, doRefreshUserAccessData, doRequestSystemInfo, doGetHostSoftware, doRefreshSoftwareData, doGetHostDiagnostics, doRequestHostDiagnostics, doGetDiagnosticDetail, doDeleteDiagnostic, doRebootHost, doGetRebootDeferral, doShutdownHost, doReenrollHost, doUpdateAgent, doRepairPackageManagers, doRequestPackages, doGetHostUbuntuPro, doAttachUbuntuPro, doDetachUbuntuPro, doEnableUbuntuProService, doDisableUbuntuProService, doChangeHostname, doRebootPreCheck, doOrchestratedReboot, getRebootOrchestrationStatus };