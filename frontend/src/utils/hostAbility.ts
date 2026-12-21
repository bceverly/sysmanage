// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

// Can this host do that?  One answer for every host action (ROADMAP 28.16,
// G1): from the agent's capability report (the commands it routes and, for
// the ones it does not, the reason per group) and, for plan-based features
// that every agent "supports" because they ride apply_deployment_plan, from
// the server's own eligibility for that feature.
//
// The server's enqueue gate (agent_capability_service.host_supports) refuses
// exactly the commands an agent left out of ``commands``.  This mirrors it so
// the button is disabled with the same answer before anything is sent:
//   * no report (older agent) ...... allowed: unknown is never refused
//   * command listed ............... allowed
//   * command not listed ........... refused, with the group's reason
// Allow/deny reads ONLY ``commands``; the command -> group table below is used
// for the reason text, so a command it does not know is still gated right.

import type { TFunction } from 'i18next';

export interface CapabilityPrivilege {
    // root, sudo or none; kept a plain string so a mode a newer agent adds
    // still type-checks.
    mode?: string;
    root?: boolean;
    escalation?: string | null;
}

export interface CapabilityReportLike {
    commands?: string[];
    unavailable?: Record<string, string>;
    partial?: Record<string, string[]>;
    not_applicable?: Record<string, string>;
    privilege?: CapabilityPrivilege | null;
}

export interface AbilityHost {
    agent_capabilities?: CapabilityReportLike | null;
    platform?: string | null;
    // The heartbeat's "can this agent reach root?" flag.  Consulted only when
    // there is no capability report (an older agent), and only for the
    // privileged commands -- the UI disabled those on it before 28.16 too.
    is_agent_privileged?: boolean | null;
}

/** A server-side eligibility answer for a plan-based feature. */
export interface ServerEligibility {
    eligible?: boolean | null;
    reason?: string | null;
    // The server's own (translated) sentence, preferred when present.
    detail?: string | null;
}

export interface AbilityCode {
    allowed: boolean;
    code: string | null;
    group: string | null;
}

export interface HostAbility {
    allowed: boolean;
    code: string | null;
    reason: string | null;
}

// The agent's command groups (sysmanage-agent core/capabilities.py
// CAPABILITY_GROUPS), inverted.  Only for the reason text: see above.
const GROUPS: Record<string, string[]> = {
    inventory: ['get_system_info', 'update_os_version', 'update_hardware', 'update_user_access', 'collect_roles'],
    packages: ['install_package', 'install_packages', 'uninstall_packages', 'collect_available_packages', 'enable_package_manager'],
    os_updates: ['update_system', 'check_updates', 'apply_updates', 'check_reboot_status'],
    os_upgrade: ['os_release_upgrade'],
    repositories: [
        'list_third_party_repositories', 'add_third_party_repository', 'delete_third_party_repositories',
        'enable_third_party_repositories', 'disable_third_party_repositories',
    ],
    gpg_keys: ['install_gpg_key', 'remove_gpg_key'],
    services: ['restart_service', 'service_control', 'get_service_status'],
    power: ['reboot_system', 'shutdown_system'],
    processes: ['collect_processes', 'kill_process'],
    scripts: ['execute_script'],
    config_management: ['apply_config_profile'],
    query_packs: ['run_query_pack'],
    shell: ['execute_shell'],
    diagnostics: ['collect_diagnostics', 'get_capabilities'],
    certificates: ['collect_certificates'],
    users_groups: ['create_host_user', 'create_host_group', 'delete_host_user', 'delete_host_group'],
    hostname: ['change_hostname'],
    fips: ['fips_enable', 'fips_disable'],
    ubuntu_pro: ['ubuntu_pro_attach', 'ubuntu_pro_detach', 'ubuntu_pro_enable_service', 'ubuntu_pro_disable_service'],
    custom_metrics: ['sync_custom_metrics'],
    network_discovery: ['configure_network_discovery', 'run_network_sweep'],
    malware: ['run_malware_scan', 'quarantine_file', 'restore_file'],
    time_sync: ['resync_clock'],
    host_certificate: ['request_host_certificate'],
    compliance_evidence: ['collect_compliance_evidence'],
    backup: ['backup_configure', 'backup_run', 'backup_restore'],
    backup_equip: ['equip_backup'],
    package_manager_repair: ['repair_package_manager'],
    package_cleanup: ['package_cleanup'],
    deployment: [
        'deploy_files', 'execute_command_sequence', 'apply_deployment_plan', 'ensure_swap', 'remove_swap',
        'refresh_ca_trust',
    ],
    agent_update: ['update_agent'],
    virtualization: [
        'check_virtualization_support', 'enable_wsl', 'initialize_lxd', 'initialize_vmm', 'initialize_kvm',
        'initialize_bhyve', 'disable_bhyve', 'enable_kvm_modules', 'disable_kvm_modules',
        'setup_kvm_networking', 'list_kvm_networks',
    ],
    child_hosts: [
        'list_child_hosts', 'create_child_host', 'start_child_host', 'stop_child_host',
        'restart_child_host', 'delete_child_host', 'update_child_agent',
    ],
};

export const COMMAND_GROUP: Readonly<Record<string, string>> = Object.freeze(
    Object.fromEntries(
        Object.entries(GROUPS).flatMap(([group, commands]) => commands.map((command) => [command, group])),
    ),
);

// Commands an agent with no path to root suppresses (sysmanage-agent
// core/capability_probes.py PRIVILEGED_COMMANDS).  When only part of a group
// is suppressed the report says "partial" without a per-command reason; this
// recovers it for an agent that reported ``privilege.mode == "none"``.
const PRIVILEGED_LIST = [
    'restart_service', 'service_control', 'reboot_system', 'shutdown_system', 'os_release_upgrade',
    'fips_enable', 'fips_disable', 'add_third_party_repository', 'delete_third_party_repositories',
    'enable_third_party_repositories', 'disable_third_party_repositories', 'kill_process',
    'create_host_user', 'create_host_group', 'delete_host_user', 'delete_host_group', 'change_hostname',
    'ubuntu_pro_attach', 'ubuntu_pro_detach', 'ubuntu_pro_enable_service', 'ubuntu_pro_disable_service',
    'resync_clock', 'ensure_swap', 'remove_swap', 'quarantine_file', 'restore_file', 'package_cleanup',
    'repair_package_manager', 'enable_kvm_modules', 'disable_kvm_modules', 'backup_configure',
    'backup_run', 'backup_restore', 'equip_backup', 'refresh_ca_trust',
];
export const PRIVILEGED_COMMANDS: ReadonlySet<string> = new Set(PRIVILEGED_LIST);

// What the UI already refused on ``is_agent_privileged == false`` before
// 28.16: the privileged commands plus the package, certificate and plan
// actions.  Used only for an agent whose report carries no privilege block.
const LEGACY_PRIVILEGED: ReadonlySet<string> = new Set([
    ...PRIVILEGED_LIST,
    'install_package', 'install_packages', 'uninstall_packages', 'collect_certificates',
    'apply_deployment_plan', 'deploy_files',
]);

const ALLOWED: AbilityCode = { allowed: true, code: null, group: null };

/** The reason code for one command the report does not list. */
const refusalCode = (report: CapabilityReportLike, command: string): AbilityCode => {
    const group = COMMAND_GROUP[command] ?? null;
    if (group && report.not_applicable?.[group]) {
        return { allowed: false, code: report.not_applicable[group], group };
    }
    if (group && report.unavailable?.[group]) {
        return { allowed: false, code: report.unavailable[group], group };
    }
    if (report.privilege?.mode === 'none' && PRIVILEGED_COMMANDS.has(command)) {
        return { allowed: false, code: 'not_privileged', group };
    }
    return { allowed: false, code: 'not_advertised', group };
};

/**
 * Whether the host's agent routes ``command`` (every one of them, when a
 * list is given), and the reason CODE when it does not.  Mirrors the server's
 * three-valued gate: a host that never reported is allowed.
 */
export const abilityCode = (
    host: AbilityHost | null | undefined,
    command: string | readonly string[],
): AbilityCode => {
    const report = host?.agent_capabilities;
    const routed = report?.commands;
    const wanted = typeof command === 'string' ? [command] : command;
    if (report && Array.isArray(routed) && routed.length > 0) {
        const missing = wanted.find((name) => !routed.includes(name));
        if (missing) {
            return refusalCode(report, missing);
        }
        if (report.privilege?.mode) {
            // An agent that reports how it reaches root has already left out
            // what it cannot run: the list is the whole answer.
            return ALLOWED;
        }
    }
    // No report, or one from before the privilege block: the heartbeat's flag
    // is all there is, and the UI refused privileged actions on it before.
    const privileged = wanted.find((name) => LEGACY_PRIVILEGED.has(name));
    if (privileged && host?.is_agent_privileged === false) {
        return { allowed: false, code: 'not_privileged', group: COMMAND_GROUP[privileged] ?? null };
    }
    return ALLOWED;
};

/**
 * The tool a group needs when the agent reports it ``missing_tool``.  The
 * agent sends only the code; naming the tool turns "a required tool is not
 * installed" into something an operator can act on.  Product and package
 * names, so not translated.  Groups absent here keep the generic message.
 */
export const missingToolFor = (group: string, platform?: string | null): string | undefined => {
    const windows = platform === 'Windows';
    switch (group) {
        case 'config_management':
            return windows ? 'DSC (dsc.exe)' : 'ansible-core';
        case 'malware':
            return windows ? 'ClamWin or ClamAV' : 'ClamAV';
        case 'ubuntu_pro':
            return 'ubuntu-pro-client';
        case 'virtualization':
            return 'libvirt (virsh) or LXD';
        case 'backup':
            return 'restate';
        default:
            return undefined;
    }
};

/**
 * A capability reason CODE in the operator's language.  Codes come from the
 * agent (never prose) so they can be localized here; an unknown code from a
 * newer agent is shown as-is rather than swallowed.
 */
export const capabilityReasonText = (
    t: TFunction,
    code: string,
    group?: string | null,
    platform?: string | null,
): string => {
    const tool = (code === 'missing_tool' || code === 'tool_outdated') && group
        ? missingToolFor(group, platform)
        : undefined;
    if (tool && code === 'tool_outdated') {
        return t('hostCapabilities.reasonOutdatedNamedTool', 'Requires a newer {{tool}} than this host has', { tool });
    }
    if (tool) {
        return t('hostCapabilities.reasonMissingNamedTool', 'Requires {{tool}}, which is not installed on this host', { tool });
    }
    const known: Record<string, string> = {
        no_handler: t('hostCapabilities.reasonNoHandler', 'Not built into this agent'),
        unsupported_os: t('hostCapabilities.reasonUnsupportedOs', 'Not supported on this OS'),
        unsupported_arch: t('hostCapabilities.reasonUnsupportedArch', 'No build for this architecture'),
        missing_tool: t('hostCapabilities.reasonMissingTool', 'A required tool is not installed on this host'),
        tool_outdated: t('hostCapabilities.reasonToolOutdated', 'A required tool on this host is too old'),
        // An agent from before NFS was dropped for backups (28.10) still
        // wants an NFS client: a newer agent needs none.
        missing_nfs_client: t('backups.reason.agentOutdated', 'Upgrade the agent'),
        wrong_platform: t('hostCapabilities.reasonWrongPlatform', 'Not applicable to this operating system'),
        no_zfs: t('hostCapabilities.reasonNoZfs', 'Needs ZFS, which this host does not use'),
        build_excluded: t('hostCapabilities.reasonBuildExcluded', 'Omitted from this agent build'),
        not_privileged: t(
            'hostCapabilities.reasonNotPrivileged',
            'The agent has no root access on this host (it runs unprivileged and cannot use sudo or doas)',
        ),
        not_advertised: t('hostCapabilities.reasonNotAdvertised', 'The agent on this host does not offer this action'),
        // Child-host commands the agent no longer runs directly: the Pro+
        // engine manages child hosts through deployment plans (28.16 C-1).
        engine_plan: t(
            'hostCapabilities.reasonEnginePlan',
            'Runs only as a SysManage deployment plan, not as a direct agent command',
        ),
        // Release upgrades (28.16 G24): the OS has no unattended upgrade.
        rolling_release: t(
            'hostCapabilities.reasonRollingRelease',
            'A rolling release: there is no newer release to upgrade to',
        ),
        no_in_place_upgrade: t(
            'hostCapabilities.reasonNoInPlaceUpgrade',
            'This release has no in-place upgrade to a newer one',
        ),
        needs_volume_owner: t(
            'hostCapabilities.reasonNeedsVolumeOwner',
            "Needs a volume owner's password (Apple Silicon): set it with Set volume owner password",
        ),
        windows_server: t(
            'hostCapabilities.reasonWindowsServer',
            'Windows Server has no feature updates; an in-place upgrade needs the installation media',
        ),
        // A snap-strict or Flatpak agent: its sandbox cannot do privileged work.
        sandboxed: t(
            'hostCapabilities.reasonSandboxed',
            'The agent runs in a sandbox (strict snap or Flatpak) that cannot do privileged work',
        ),
        // The host owner switched the feature off in the agent's own
        // configuration file (config_management.enabled: false).
        turned_off_on_host: t(
            'hostCapabilities.reasonTurnedOffOnHost',
            "Turned off in this host's agent configuration file",
        ),
    };
    return known[code] || code;
};

/**
 * A server-side eligibility reason CODE in the operator's language, for the
 * codes the plan builders and eligibility endpoints return.  The server's
 * own ``detail`` sentence wins when it sent one.
 */
export const eligibilityReasonText = (t: TFunction, eligibility: ServerEligibility): string => {
    if (eligibility.detail) {
        return eligibility.detail;
    }
    const code = eligibility.reason || '';
    const known: Record<string, string> = {
        unsupported_platform: t('hostAbility.reasonUnsupportedPlatform', 'Not available on this operating system yet'),
        no_plan: t('hostAbility.reasonNoPlan', 'SysManage has no way to do this on this operating system yet'),
        engine_not_loaded: t('hostAbility.reasonEngineNotLoaded', 'Needs a Pro+ module that is not loaded on this server'),
        not_licensed: t('hostAbility.reasonNotLicensed', 'Needs a Pro+ license'),
        no_hypervisor_support: t('hostAbility.reasonNoHypervisor', 'No supported hypervisor on this operating system yet'),
        already_installed: t('hostAbility.reasonAlreadyInstalled', 'Already installed on this host'),
        grafana_disabled: t('hostAbility.reasonGrafanaDisabled', 'The Grafana integration is not enabled in Settings'),
        permission_denied: t('hostAbility.reasonPermissionDenied', 'Your role does not allow this'),
        not_privileged: t(
            'hostCapabilities.reasonNotPrivileged',
            'The agent has no root access on this host (it runs unprivileged and cannot use sudo or doas)',
        ),
    };
    return known[code] || code || t('hostAbility.reasonNotEligible', 'Not available on this host');
};

export interface HostAbilityOptions {
    eligibility?: ServerEligibility | null;
}

/** The full answer: allowed, the code, and the translated reason. */
export const hostAbility = (
    t: TFunction,
    host: AbilityHost | null | undefined,
    command: string | readonly string[] | null,
    options: HostAbilityOptions = {},
): HostAbility => {
    if (command) {
        const verdict = abilityCode(host, command);
        if (!verdict.allowed && verdict.code) {
            return {
                allowed: false,
                code: verdict.code,
                reason: capabilityReasonText(t, verdict.code, verdict.group, host?.platform),
            };
        }
    }
    const eligibility = options.eligibility;
    if (eligibility?.eligible === false) {
        return {
            allowed: false,
            code: eligibility.reason || 'not_eligible',
            reason: eligibilityReasonText(t, eligibility),
        };
    }
    return { allowed: true, code: null, reason: null };
};
