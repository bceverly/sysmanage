// Copyright (c) 2024-2026 Bryan Everly
// Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
// See the LICENSE file in the project root for the full terms.

import axiosInstance from './api';

export interface UserPermissions {
    is_admin: boolean;
    permissions: {
        [key: string]: boolean;
    };
}

// Cache for user permissions
let permissionsCache: UserPermissions | null = null;

/**
 * Fetch user permissions from the API
 */
export const fetchUserPermissions = async (): Promise<UserPermissions> => {
    const response = await axiosInstance.get<UserPermissions>('/api/v1/user/permissions');
    permissionsCache = response.data;
    return response.data;
};

/**
 * Get cached permissions or fetch if not cached
 */
export const getUserPermissions = async (): Promise<UserPermissions> => {
    if (permissionsCache) {
        return permissionsCache;
    }
    return await fetchUserPermissions();
};

/**
 * Check if user has a specific permission (async - fetches if not cached)
 */
export const hasPermission = async (permissionName: string): Promise<boolean> => {
    const permissions = await getUserPermissions();
    // Use hasOwnProperty to prevent prototype pollution attacks
    return Object.hasOwn(permissions.permissions, permissionName)
        && permissions.permissions[permissionName] === true; // nosemgrep: detect-object-injection
};

/**
 * Check if user has a specific permission (sync - uses cache only)
 * Returns false if permissions not yet cached. Use in JSX where sync check is needed.
 */
export const hasPermissionSync = (permissionName: string): boolean => {
    if (!permissionsCache) {
        return false;
    }
    // Use hasOwnProperty to prevent prototype pollution attacks
    return Object.hasOwn(permissionsCache.permissions, permissionName)
        && permissionsCache.permissions[permissionName] === true; // nosemgrep: detect-object-injection
};

/**
 * Clear the permissions cache (call on logout)
 */
export const clearPermissionsCache = (): void => {
    permissionsCache = null;
};

/**
 * Refresh permissions cache
 */
export const refreshPermissions = async (): Promise<UserPermissions> => {
    return await fetchUserPermissions();
};

// Security role names (matching backend enum)
export const SecurityRoles = {
    // Host Management
    // - General Host Operations (alphabetical)
    APPROVE_HOST_REGISTRATION: 'Approve Host Registration',
    DELETE_HOST: 'Delete Host',
    EDIT_HOST_HOSTNAME: 'Edit Host Hostname',
    EDIT_TAGS: 'Edit Tags',
    VIEW_HOST_DETAILS: 'View Host Details',
    // - Host Power Operations (alphabetical)
    REBOOT_HOST: 'Reboot Host',
    SHUTDOWN_HOST: 'Shutdown Host',
    UPDATE_AGENT: 'Update Agent',
    // - Host Service Operations (alphabetical)
    RESTART_HOST_SERVICE: 'Restart Host Service',
    START_HOST_SERVICE: 'Start Host Service',
    STOP_HOST_SERVICE: 'Stop Host Service',
    // - Host Process Operations (Phase 13.3)
    KILL_HOST_PROCESS: 'Kill Host Process',
    // - Unenrolled Asset Discovery (Phase 21.6)
    MANAGE_NETWORK_DISCOVERY: 'Manage Network Discovery',
    MANAGE_ASSET_TAGS: 'Manage Asset Tags',
    MANAGE_TIME_SYNC: 'Manage Time Sync',
    RESYNC_HOST_CLOCK: 'Resync Host Clock',
    MANAGE_HARDWARE_HEALTH: 'Manage Hardware Health',
    MANAGE_BACKUPS: 'Manage Backups',
    RESTORE_FILES: 'Restore Files',
    // iCloud Photos to local, on the backup storage host (24.12)
    MANAGE_CLOUD_BACKUPS: 'Manage Cloud Backups',
    RUN_MALWARE_SCANS: 'Run Malware Scans',
    QUARANTINE_MALWARE: 'Quarantine Malware',
    // - Shared state (28.5): one message to every agent; settings pushed to agents
    SEND_BROADCAST: 'Send Broadcast',
    MANAGE_AGENT_CONFIGURATION: 'Manage Agent Configuration',
    // - Provisioning (Pro+ provisioning engine, 28.5): every change and action
    MANAGE_PROVISIONING: 'Manage Provisioning',

    // Integration Management
    // - Queue Operations (alphabetical)
    DELETE_QUEUE_MESSAGE: 'Delete Queue Message',
    // - Reading failed message bodies (split out of the delete role, 2026-12-23)
    VIEW_QUEUE_MESSAGE_BODIES: 'View Queue Message Bodies',
    // - Grafana Operations (alphabetical)
    ENABLE_GRAFANA_INTEGRATION: 'Enable Grafana Integration',
    // - Graylog Operations (alphabetical)
    ENABLE_GRAYLOG_INTEGRATION: 'Enable Graylog Integration',
    // - Alert notification channels (Pro+ alerting engine, 28.5)
    MANAGE_ALERTING: 'Manage Alerting',
    // - OpenTelemetry Operations (alphabetical)
    DEPLOY_OPENTELEMETRY: 'Deploy OpenTelemetry',
    RESTART_OPENTELEMETRY_SERVICE: 'Restart OpenTelemetry Service',
    START_OPENTELEMETRY_SERVICE: 'Start OpenTelemetry Service',
    STOP_OPENTELEMETRY_SERVICE: 'Stop OpenTelemetry Service',

    // Package Management
    // - Package Operations (alphabetical)
    ADD_PACKAGE: 'Add Package',
    APPLY_HOST_OS_UPGRADE: 'Apply Host OS Upgrade',
    APPLY_SOFTWARE_UPDATE: 'Apply Software Update',
    // A Mac's volume owner password, kept in OpenBAO (2026-12-20)
    MANAGE_VOLUME_OWNER_PASSWORDS: 'Manage Volume Owner Passwords',
    // - Third-Party Repository Operations (alphabetical)
    ADD_THIRD_PARTY_REPOSITORY: 'Add Third-Party Repository',
    DELETE_THIRD_PARTY_REPOSITORY: 'Delete Third-Party Repository',
    DISABLE_THIRD_PARTY_REPOSITORY: 'Disable Third-Party Repository',
    ENABLE_THIRD_PARTY_REPOSITORY: 'Enable Third-Party Repository',
    // - Air-gap content (28.5): read, the collector side, the repository side
    VIEW_AIRGAP: 'View Air-Gap',
    MANAGE_AIRGAP_COLLECTION: 'Manage Air-Gap Collection',
    MANAGE_AIRGAP_REPOSITORY: 'Manage Air-Gap Repository',
    // - Content lifecycle (28.5): read; manage environments and content views
    VIEW_CONTENT_LIFECYCLE: 'View Content Lifecycle',
    MANAGE_CONTENT_LIFECYCLE: 'Manage Content Lifecycle',
    // - Repository mirrors and package profiles (28.5)
    MANAGE_REPOSITORY_MIRRORS: 'Manage Repository Mirrors',
    MANAGE_PACKAGE_PROFILES: 'Manage Package Profiles',

    // Report Management
    GENERATE_PDF_REPORT: 'Generate PDF Report',
    VIEW_REPORT: 'View Report',
    // - Report templates and branding (28.5)
    MANAGE_REPORT_TEMPLATES: 'Manage Report Templates',

    // Script Management
    // - Script CRUD Operations (alphabetical)
    ADD_SCRIPT: 'Add Script',
    DELETE_SCRIPT: 'Delete Script',
    EDIT_SCRIPT: 'Edit Script',
    // - Script Execution Operations (alphabetical)
    DELETE_SCRIPT_EXECUTION: 'Delete Script Execution',
    RUN_SCRIPT: 'Run Script',

    // Secrets Management
    // - Secret Operations (alphabetical)
    ADD_SECRET: 'Add Secret',
    DELETE_SECRET: 'Delete Secret',
    EDIT_SECRET: 'Edit Secret',
    // - Certificate Deployment (alphabetical)
    DEPLOY_CERTIFICATE: 'Deploy Certificate',
    // - SSH Key Deployment (alphabetical)
    DEPLOY_SSH_KEY: 'Deploy SSH Key',
    // - Vault Operations (alphabetical)
    START_VAULT: 'Start Vault',
    STOP_VAULT: 'Stop Vault',
    // - Dynamic secret leases (28.5)
    MANAGE_DYNAMIC_SECRETS: 'Manage Dynamic Secrets',

    // Security Management
    // - Antivirus Operations (alphabetical)
    DEPLOY_ANTIVIRUS: 'Deploy Antivirus',
    DISABLE_ANTIVIRUS: 'Disable Antivirus',
    ENABLE_ANTIVIRUS: 'Enable Antivirus',
    MANAGE_ANTIVIRUS_DEFAULTS: 'Manage Antivirus Defaults',
    REMOVE_ANTIVIRUS: 'Remove Antivirus',
    // - Firewall Operations (alphabetical)
    DEPLOY_FIREWALL: 'Deploy Firewall',
    DISABLE_FIREWALL: 'Disable Firewall',
    EDIT_FIREWALL_PORTS: 'Edit Firewall Ports',
    ENABLE_FIREWALL: 'Enable Firewall',
    REMOVE_FIREWALL: 'Remove Firewall',
    RESTART_FIREWALL: 'Restart Firewall',
    // - User Security Role Management (alphabetical)
    EDIT_USER_SECURITY_ROLES: 'Edit User Security Roles',
    VIEW_USER_SECURITY_ROLES: 'View User Security Roles',

    // Ubuntu Pro Management
    ATTACH_UBUNTU_PRO: 'Attach Ubuntu Pro',
    CHANGE_UBUNTU_PRO_MASTER_KEY: 'Change Ubuntu Pro Master Key',
    DETACH_UBUNTU_PRO: 'Detach Ubuntu Pro',

    // User Management
    // - User CRUD Operations (alphabetical)
    ADD_USER: 'Add User',
    DELETE_USER: 'Delete User',
    EDIT_USER: 'Edit User',
    // - User Security Operations (alphabetical)
    LOCK_USER: 'Lock User',
    RESET_USER_PASSWORD: 'Reset User Password', // NOSONAR - permission name constant, not a password
    UNLOCK_USER: 'Unlock User',

    // Server settings (28.5): settings, server and federation role, agent
    // certificates, trusted federation peers, test email
    MANAGE_SERVER_SETTINGS: 'Manage Server Settings',

    // Multi-tenancy (control plane)
    MANAGE_TENANTS: 'Manage Tenants',

    // Audit Log Management
    VIEW_AUDIT_LOG: 'View Audit Log',
    EXPORT_AUDIT_LOG: 'Export Audit Log',

    // Default Repository Management
    ADD_DEFAULT_REPOSITORY: 'Add Default Repository',
    REMOVE_DEFAULT_REPOSITORY: 'Remove Default Repository',
    VIEW_DEFAULT_REPOSITORIES: 'View Default Repositories',

    // Enabled Package Manager Management
    ADD_ENABLED_PACKAGE_MANAGER: 'Add Enabled Package Manager',
    REMOVE_ENABLED_PACKAGE_MANAGER: 'Remove Enabled Package Manager',
    VIEW_ENABLED_PACKAGE_MANAGERS: 'View Enabled Package Managers',

    // Firewall Role Management
    ADD_FIREWALL_ROLE: 'Add Firewall Role',
    EDIT_FIREWALL_ROLE: 'Edit Firewall Role',
    DELETE_FIREWALL_ROLE: 'Delete Firewall Role',
    VIEW_FIREWALL_ROLES: 'View Firewall Roles',
    ASSIGN_HOST_FIREWALL_ROLES: 'Assign Host Firewall Roles',

    // Host Account Management
    // - Host Account (User) Operations (alphabetical)
    ADD_HOST_ACCOUNT: 'Add Host Account',
    DELETE_HOST_ACCOUNT: 'Delete Host Account',
    EDIT_HOST_ACCOUNT: 'Edit Host Account',
    // - Host Group Operations (alphabetical)
    ADD_HOST_GROUP: 'Add Host Group',
    DELETE_HOST_GROUP: 'Delete Host Group',
    EDIT_HOST_GROUP: 'Edit Host Group',

    // Virtualization Roles
    // - Child Host Operations (alphabetical)
    CONFIGURE_CHILD_HOST: 'Configure Child Host',
    CREATE_CHILD_HOST: 'Create Child Host',
    DELETE_CHILD_HOST: 'Delete Child Host',
    RESTART_CHILD_HOST: 'Restart Child Host',
    START_CHILD_HOST: 'Start Child Host',
    STOP_CHILD_HOST: 'Stop Child Host',
    VIEW_CHILD_HOST: 'View Child Host',
    // - Virtualization Enablement Operations (alphabetical)
    ENABLE_BHYVE: 'Enable bhyve',
    ENABLE_KVM: 'Enable KVM',
    ENABLE_LXD: 'Enable LXD',
    ENABLE_VMM: 'Enable VMM',
    ENABLE_WSL: 'Enable WSL'
} as const;
