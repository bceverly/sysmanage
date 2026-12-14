// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Shared types and constants extracted from HostDetail.tsx.

// Inventory filter mode (user / group / storage / network list filters).
export type HostFilterMode = 'all' | 'system' | 'regular';

// Certificate interface
export interface Certificate {
    id: string;
    certificate_name: string;
    subject: string;
    issuer: string;
    not_before: string | null;
    not_after: string | null;
    serial_number: string;
    fingerprint_sha256: string;
    is_ca: boolean;
    key_usage: string | null;
    file_path: string;
    collected_at: string | null;
    is_expired: boolean;
    days_until_expiry: number | null;
    common_name: string | null;
}

export interface HostRole {
    id: string;
    role: string;
    package_name: string;
    package_version: string | null;
    service_name: string | null;
    service_status: string | null;
    is_active: boolean;
    detected_at: string;
    updated_at: string;
}

// Child host interface
export interface ChildHost {
    id: string;
    parent_host_id: string;
    child_host_id: string | null;
    child_name: string;
    child_type: string;
    distribution: string | null;
    distribution_version: string | null;
    hostname: string | null;
    status: string;
    installation_step: string | null;
    // Provision progress (Phase 12.5).  installation_step_at is what
    // distinguishes a slow provision from a dead one.
    installation_step_number?: number | null;
    installation_total_steps?: number | null;
    installation_step_at?: string | null;
    error_message: string | null;
    created_at: string | null;
    installed_at: string | null;
    reboot_required?: boolean;
    agent_version?: string | null;
    // Sizing asked for at creation (ROADMAP 28.32); null when not set.
    configured_cpus?: number | null;
    configured_memory_mb?: number | null;
    configured_disk_gb?: number | null;
}

// What GET /virtualization/sizing answers for one child type + distribution
// (ROADMAP 28.32).  Memory is in MiB and disk in GiB, as the server keeps them.
export interface ChildHostSizingFigures {
    cpus: number | null;
    memory_mb: number | null;
    disk_gb: number | null;
}

export interface ChildHostSizing {
    child_type: string;
    supported: { cpus: boolean; memory: boolean; disk: boolean };
    // True for LXD: an empty field means no limit rather than the default.
    optional: boolean;
    defaults: ChildHostSizingFigures;
    minimums: ChildHostSizingFigures;
    maximums: ChildHostSizingFigures;
    host: {
        cpus: number | null;
        memory_mb: number | null;
        disk_free_gb: number | null;
        disk_free_reliable: boolean;
        disk_path: string | null;
    };
}

// Virtualization status state
export interface VirtualizationStatus {
    supported_types: string[];
    // Why there is nothing to offer (28.16 G22): "no_hypervisor_support"
    // (macOS, NetBSD) or "unknown_platform"; null when types are offered.
    unsupported_reason?: string | null;
    capabilities: {
        wsl?: {
            available: boolean;
            enabled: boolean;
            needs_enable: boolean;
            needs_bios_virtualization?: boolean;
            version?: string;
            default_version?: number;
        };
        lxd?: {
            available: boolean;
            installed: boolean;
            initialized: boolean;
            user_in_group: boolean;
            needs_install: boolean;
            needs_init: boolean;
            snap_available: boolean;
        };
        vmm?: {
            available: boolean;
            enabled: boolean;
            running: boolean;
            initialized: boolean;
            kernel_supported: boolean;
            needs_enable: boolean;
        };
        kvm?: {
            available: boolean;
            installed: boolean;
            enabled: boolean;
            running: boolean;
            initialized: boolean;
            needs_install: boolean;
            needs_enable: boolean;
        };
        bhyve?: {
            available: boolean;
            enabled: boolean;
            running: boolean;
            initialized: boolean;
            kernel_supported: boolean;
            needs_enable: boolean;
        };
        [key: string]: unknown;
    };
    reboot_required: boolean;
}

export interface InstallationHistoryItem {
    request_id: string;  // UUID that groups packages
    requested_by: string;
    status: string;
    operation_type: string;  // install or uninstall
    requested_at: string;
    completed_at?: string;
    result_log?: string;
    package_names: string;  // Comma-separated list of package names
    installed_version?: string;
    error_message?: string;
    installation_log?: string;
}

export interface ChildHostFormData {
    childType: string;
    distribution: string;
    containerName: string;
    vmName: string;
    hostname: string;
    username: string;
    password: string;
    confirmPassword: string;
    rootPassword: string;
    confirmRootPassword: string;
    autoApprove: boolean;
    // Windows Server child hosts (Phase 12.5).  Only read when the selected
    // distribution is a Windows one; ignored for every other guest.
    windowsEdition: string;
    windowsProductKey: string;
    windowsIsoPath: string;
    windowsTimezone: string;
    windowsLocale: string;
    // Domain join is opt-in -- an empty domain means a workgroup machine.
    windowsJoinDomain: string;
    windowsDomainOu: string;
    windowsDomainUser: string;
    windowsDomainPassword: string;
    // Sizing (ROADMAP 28.32), as typed: vCPUs, memory in GiB, disk in GiB.
    // Empty means the server's default (VMs) or no limit (LXD).
    cpus?: string;
    memoryGib?: string;
    diskGib?: string;
}

// The install.wim editions virtualization_engine knows how to deploy.  The
// values are the engine's own keys, NOT display text: an unknown value falls
// back to standard-core there, so a typo here silently installs the wrong SKU.
export const WINDOWS_EDITIONS = [
    { value: 'standard-core', labelKey: 'hostDetail.windowsEditionStandardCore', label: 'Standard (Core, no GUI)' },
    { value: 'standard-desktop', labelKey: 'hostDetail.windowsEditionStandardDesktop', label: 'Standard (Desktop Experience)' },
    { value: 'datacenter-core', labelKey: 'hostDetail.windowsEditionDatacenterCore', label: 'Datacenter (Core, no GUI)' },
    { value: 'datacenter-desktop', labelKey: 'hostDetail.windowsEditionDatacenterDesktop', label: 'Datacenter (Desktop Experience)' },
] as const;

export interface AvailableDistribution {
    id: string;
    display_name: string;
    install_identifier: string;
    child_type: string;
}

export type OpenTelemetryStatus = {
    deployed: boolean;
    service_status: string;
    grafana_url: string | null;
    grafana_configured: boolean;
} | null;

// Two-pane Host Detail: the (~15) tabs are grouped into a categorized left rail
// instead of one long horizontal strip.  Unmapped tab ids fall into "Overview".
export const HOST_CATEGORY_ORDER = [
  'overview', 'software', 'security', 'operations', 'access', 'virtualization',
] as const;
export const HOST_CAT_LABEL = new Map<string, { key: string; def: string }>([
  ['overview', { key: 'hostDetail.cat.overview', def: 'Overview' }],
  ['software', { key: 'hostDetail.cat.software', def: 'Software' }],
  ['security', { key: 'hostDetail.cat.security', def: 'Security' }],
  ['operations', { key: 'hostDetail.cat.operations', def: 'Operations' }],
  ['access', { key: 'hostDetail.cat.access', def: 'Access' }],
  ['virtualization', { key: 'hostDetail.cat.virtualization', def: 'Virtualization' }],
]);
export const HOST_TAB_CATEGORY = new Map<string, string>([
  ['info', 'overview'], ['hardware', 'overview'], ['advisor', 'overview'],
  ['software', 'software'], ['software-changes', 'software'], ['third-party-repos', 'software'],
  ['ubuntu-pro', 'software'], ['proplus-advisory', 'software'], ['proplus-lifecycle', 'software'],
  ['security', 'security'], ['compliance', 'security'], ['proplus-compliance', 'security'],
  ['fips-compliance', 'security'], ['certificates', 'security'], ['proplus-vuln', 'security'],
  ['processes', 'operations'], ['automation', 'operations'], ['backup', 'operations'],
  ['server-roles', 'operations'], ['diagnostics', 'operations'],
  ['image-mode', 'operations'],
  ['proplus-health', 'operations'], ['proplus-alerting', 'operations'], ['proplus-audit', 'operations'],
  ['access', 'access'], ['proplus-secrets', 'access'],
  ['child-hosts', 'virtualization'], ['proplus-containers', 'virtualization'],
]);
