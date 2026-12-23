# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Security roles enumeration and permission checking.

This module provides an enumeration of all security roles in the system
and utilities for checking user permissions.
"""

from enum import Enum
from typing import List, Set
from uuid import UUID

from sqlalchemy.orm import Session

from backend.persistence.models import SecurityRole, UserSecurityRole


class SecurityRoles(str, Enum):
    """
    Enumeration of all security roles in SysManage.

    These correspond to the roles defined in the database migration
    54fcacb0e742_add_security_roles_and_permissions.py

    The string values are the exact role names as stored in the database.
    """

    # Host Management Roles
    # - General Host Operations (alphabetical)
    APPROVE_HOST_REGISTRATION = "Approve Host Registration"
    DELETE_HOST = "Delete Host"
    EDIT_HOST_HOSTNAME = "Edit Host Hostname"
    EDIT_TAGS = "Edit Tags"
    VIEW_HOST_DETAILS = "View Host Details"
    # - Host Power Operations (alphabetical)
    REBOOT_HOST = "Reboot Host"
    SHUTDOWN_HOST = "Shutdown Host"
    UPDATE_AGENT = "Update Agent"
    # - Host Service Operations (alphabetical)
    RESTART_HOST_SERVICE = "Restart Host Service"
    START_HOST_SERVICE = "Start Host Service"
    STOP_HOST_SERVICE = "Stop Host Service"
    # - Host Process Operations (Phase 13.3)
    KILL_HOST_PROCESS = "Kill Host Process"
    # - Custom Metrics & Graphs (Pro+ observability_engine -- Slice 1)
    MANAGE_CUSTOM_METRICS = "Manage Custom Metrics"
    # - Unenrolled Asset Discovery (Enterprise asset_discovery_engine -- 21.6)
    MANAGE_NETWORK_DISCOVERY = "Manage Network Discovery"
    # - Asset tags on the machine, and the tenant's naming scheme (23.2)
    MANAGE_ASSET_TAGS = "Manage Asset Tags"
    # - Clock offset bounds and, from S5, the fleet NTP policy (23.3)
    MANAGE_TIME_SYNC = "Manage Time Sync"
    RESYNC_HOST_CLOCK = "Resync Host Clock"
    # - Hardware health events: acknowledge / resolve (23.1)
    MANAGE_HARDWARE_HEALTH = "Manage Hardware Health"
    # - Backups with restate (Phase 24): set targets and policies, run a
    #   backup now; restoring is granted apart -- it puts files back on a host.
    MANAGE_BACKUPS = "Manage Backups"
    RESTORE_FILES = "Restore Files"
    # - Cloud storage to local: iCloud Photos (24.12): add accounts, enter
    #   two-factor codes, run now, enable it on the storage host.
    MANAGE_CLOUD_BACKUPS = "Manage Cloud Backups"
    # - Malware Detection (Enterprise malware_engine -- 21.3).  Two roles:
    #   moving a file off a host can break it, so quarantine is granted apart
    #   from scanning.
    RUN_MALWARE_SCANS = "Run Malware Scans"
    QUARANTINE_MALWARE = "Quarantine Malware"
    # - Shared-state roles (28.5), seeded + granted to admins and full holders
    #   by migration q154sharedroles: one message to every agent; logging,
    #   WebSocket and server connection settings pushed to agents.
    SEND_BROADCAST = "Send Broadcast"
    MANAGE_AGENT_CONFIGURATION = "Manage Agent Configuration"
    # - Provisioning (Pro+ provisioning_engine; 28.5, q158rolekeychain):
    #   install sources, install assignments, discovered hosts, boot media,
    #   readiness installs and compute provisioning.  Viewing them needs it
    #   too (2026-12-18); the machines being installed use their own tokens.
    MANAGE_PROVISIONING = "Manage Provisioning"

    # Integration Management Roles
    # - Queue Operations (alphabetical)
    DELETE_QUEUE_MESSAGE = "Delete Queue Message"
    # - Reading failed message bodies (2026-12-23, q178qbodies): split out of
    #   Delete Queue Message; secrets inside bodies stay masked for everyone.
    VIEW_QUEUE_MESSAGE_BODIES = "View Queue Message Bodies"
    # - Grafana Operations (alphabetical)
    ENABLE_GRAFANA_INTEGRATION = "Enable Grafana Integration"
    # - Graylog Operations (alphabetical)
    CONNECT_HOST_TO_GRAYLOG = "Connect Host to Graylog"
    ENABLE_GRAYLOG_INTEGRATION = "Enable Graylog Integration"
    # - Alert notification channels (Pro+ alerting_engine; 28.5,
    #   q158rolekeychain): each channel makes the server call a URL.
    MANAGE_ALERTING = "Manage Alerting"
    # - OpenTelemetry Operations (alphabetical)
    DEPLOY_OPENTELEMETRY = "Deploy OpenTelemetry"
    RESTART_OPENTELEMETRY_SERVICE = "Restart OpenTelemetry Service"
    START_OPENTELEMETRY_SERVICE = "Start OpenTelemetry Service"
    STOP_OPENTELEMETRY_SERVICE = "Stop OpenTelemetry Service"

    # Package Management Roles
    # - Package Operations (alphabetical)
    ADD_PACKAGE = "Add Package"
    APPLY_HOST_OS_UPGRADE = "Apply Host OS Upgrade"
    APPLY_SOFTWARE_UPDATE = "Apply Software Update"
    # - A Mac's volume owner password (2026-12-20, q164volowner): Apple
    #   Silicon installs macOS updates only with it; kept in OpenBAO.
    MANAGE_VOLUME_OWNER_PASSWORDS = "Manage Volume Owner Passwords"
    REMOVE_PACKAGE = "Remove Package"
    # - Third-Party Repository Operations (alphabetical)
    ADD_THIRD_PARTY_REPOSITORY = "Add Third-Party Repository"
    DELETE_THIRD_PARTY_REPOSITORY = "Delete Third-Party Repository"
    DISABLE_THIRD_PARTY_REPOSITORY = "Disable Third-Party Repository"
    ENABLE_THIRD_PARTY_REPOSITORY = "Enable Third-Party Repository"
    # - Air-gap content (28.5): see what is collected and imported; run the
    #   collector side (schedules, runs, media, bundles); run the repository
    #   side (import drive, ingest, trusted collector keys, agent mirrors).
    #   Seeded + granted to admins and full holders by migration q152airgaproles.
    VIEW_AIRGAP = "View Air-Gap"
    MANAGE_AIRGAP_COLLECTION = "Manage Air-Gap Collection"
    MANAGE_AIRGAP_REPOSITORY = "Manage Air-Gap Repository"
    # - Content lifecycle (28.5): see environments, content views, versions
    #   and bindings; create, edit, delete and reorder them.  Publish, promote
    #   and serving keep their own package roles.  Seeded + granted to admins
    #   and full holders by migration q153clmroles.
    VIEW_CONTENT_LIFECYCLE = "View Content Lifecycle"
    MANAGE_CONTENT_LIFECYCLE = "Manage Content Lifecycle"
    # - Repository mirrors and package profiles (28.5, q154sharedroles).
    MANAGE_REPOSITORY_MIRRORS = "Manage Repository Mirrors"
    MANAGE_PACKAGE_PROFILES = "Manage Package Profiles"

    # Report Management Roles
    GENERATE_PDF_REPORT = "Generate PDF Report"
    VIEW_REPORT = "View Report"
    # - Report templates and branding (28.5, q154sharedroles).
    MANAGE_REPORT_TEMPLATES = "Manage Report Templates"

    # Script Management Roles
    # - Script CRUD Operations (alphabetical)
    ADD_SCRIPT = "Add Script"
    DELETE_SCRIPT = "Delete Script"
    EDIT_SCRIPT = "Edit Script"
    # - Script Execution Operations (alphabetical)
    DELETE_SCRIPT_EXECUTION = "Delete Script Execution"
    RUN_SCRIPT = "Run Script"

    # Secrets Management Roles
    # - Secret Operations (alphabetical)
    ADD_SECRET = "Add Secret"  # nosec B105  # RBAC role name, not a password
    DELETE_SECRET = "Delete Secret"  # nosec B105  # RBAC role name, not a password
    EDIT_SECRET = "Edit Secret"  # nosec B105  # RBAC role name, not a password
    # - Certificate Deployment (alphabetical)
    DEPLOY_CERTIFICATE = "Deploy Certificate"
    # - SSH Key Deployment (alphabetical)
    DEPLOY_SSH_KEY = "Deploy SSH Key"
    # - GPG Key Management (GPG Key Management feature)
    MANAGE_GPG_KEYS = "Manage GPG Keys"
    # - Vault Operations (alphabetical)
    START_VAULT = "Start Vault"
    STOP_VAULT = "Stop Vault"
    # - Dynamic secret leases: issue, revoke, reconcile (28.5, q154sharedroles)
    MANAGE_DYNAMIC_SECRETS = "Manage Dynamic Secrets"  # nosec B105  # RBAC role name

    # Security Management Roles
    # - Antivirus Operations (alphabetical)
    DEPLOY_ANTIVIRUS = "Deploy Antivirus"
    DISABLE_ANTIVIRUS = "Disable Antivirus"
    ENABLE_ANTIVIRUS = "Enable Antivirus"
    MANAGE_ANTIVIRUS_DEFAULTS = "Manage Antivirus Defaults"
    REMOVE_ANTIVIRUS = "Remove Antivirus"
    # - Firewall Operations (alphabetical)
    DEPLOY_FIREWALL = "Deploy Firewall"
    DISABLE_FIREWALL = "Disable Firewall"
    EDIT_FIREWALL_PORTS = "Edit Firewall Ports"
    ENABLE_FIREWALL = "Enable Firewall"
    REMOVE_FIREWALL = "Remove Firewall"
    RESTART_FIREWALL = "Restart Firewall"
    # - User Security Role Management (alphabetical)
    EDIT_USER_SECURITY_ROLES = "Edit User Security Roles"
    VIEW_USER_SECURITY_ROLES = "View User Security Roles"

    # Ubuntu Pro Management Roles
    ATTACH_UBUNTU_PRO = "Attach Ubuntu Pro"
    CHANGE_UBUNTU_PRO_MASTER_KEY = "Change Ubuntu Pro Master Key"
    DETACH_UBUNTU_PRO = "Detach Ubuntu Pro"

    # User Management Roles
    # - User CRUD Operations (alphabetical)
    ADD_USER = "Add User"
    DELETE_USER = "Delete User"
    EDIT_USER = "Edit User"
    # - Multi-Tenancy (Phase 13.1): provision / delete tenants from the
    #   control plane.  Seeded + backfilled to admins by migration o12mgttenant.
    MANAGE_TENANTS = "Manage Tenants"
    # - User Security Operations (alphabetical)
    LOCK_USER = "Lock User"
    RESET_USER_PASSWORD = (
        "Reset User Password"  # nosec B105  # RBAC role name, not a password
    )
    UNLOCK_USER = "Unlock User"

    # Audit Log Management Roles
    VIEW_AUDIT_LOG = "View Audit Log"
    EXPORT_AUDIT_LOG = "Export Audit Log"

    # Default Repository Management Roles
    ADD_DEFAULT_REPOSITORY = "Add Default Repository"
    REMOVE_DEFAULT_REPOSITORY = "Remove Default Repository"
    VIEW_DEFAULT_REPOSITORIES = "View Default Repositories"

    # Enabled Package Manager Management Roles
    ADD_ENABLED_PACKAGE_MANAGER = "Add Enabled Package Manager"
    REMOVE_ENABLED_PACKAGE_MANAGER = "Remove Enabled Package Manager"
    VIEW_ENABLED_PACKAGE_MANAGERS = "View Enabled Package Managers"

    # Server Settings Roles (Settings group; 28.5, q154sharedroles): server
    # settings, server and federation role, agent certificate mode, trusted
    # federation peers, test email.
    MANAGE_SERVER_SETTINGS = "Manage Server Settings"

    # Firewall Role Management Roles
    ADD_FIREWALL_ROLE = "Add Firewall Role"
    EDIT_FIREWALL_ROLE = "Edit Firewall Role"
    DELETE_FIREWALL_ROLE = "Delete Firewall Role"
    VIEW_FIREWALL_ROLES = "View Firewall Roles"
    ASSIGN_HOST_FIREWALL_ROLES = "Assign Host Firewall Roles"

    # Host Account Management Roles
    # - Host Account (User) Operations (alphabetical)
    ADD_HOST_ACCOUNT = "Add Host Account"
    DELETE_HOST_ACCOUNT = "Delete Host Account"
    EDIT_HOST_ACCOUNT = "Edit Host Account"
    # - Host Group Operations (alphabetical)
    ADD_HOST_GROUP = "Add Host Group"
    DELETE_HOST_GROUP = "Delete Host Group"
    EDIT_HOST_GROUP = "Edit Host Group"

    # Virtualization Roles
    # - Child Host Operations (alphabetical)
    CONFIGURE_CHILD_HOST = "Configure Child Host"
    CREATE_CHILD_HOST = "Create Child Host"
    DELETE_CHILD_HOST = "Delete Child Host"
    RESTART_CHILD_HOST = "Restart Child Host"
    START_CHILD_HOST = "Start Child Host"
    STOP_CHILD_HOST = "Stop Child Host"
    VIEW_CHILD_HOST = "View Child Host"
    # - Virtualization Enablement Operations (alphabetical)
    ENABLE_BHYVE = "Enable bhyve"
    ENABLE_KVM = "Enable KVM"
    ENABLE_LXD = "Enable LXD"
    ENABLE_VMM = "Enable VMM"
    ENABLE_WSL = "Enable WSL"


class UserRoleCache:
    """
    Cache of user security roles for quick permission checking.

    This is typically populated at login time and attached to the user session.
    """

    def __init__(self, user_id: UUID, role_names: Set[str]):
        """
        Initialize the role cache.

        Args:
            user_id: The UUID of the user
            role_names: Set of role names the user has
        """
        self.user_id = user_id
        self._role_names = role_names
        self._role_enums = self._convert_to_enums(role_names)

    def _convert_to_enums(self, role_names: Set[str]) -> Set[SecurityRoles]:
        """Convert role name strings to enum values."""
        role_enums = set()
        for role_name in role_names:
            try:
                # Find the matching enum value
                role_enum = SecurityRoles(role_name)
                role_enums.add(role_enum)
            except ValueError:
                # Role name doesn't match any enum - log warning but continue
                pass
        return role_enums

    def has_role(self, role: SecurityRoles) -> bool:
        """
        Check if the user has a specific security role.

        Args:
            role: The SecurityRoles enum value to check

        Returns:
            True if the user has the role, False otherwise
        """
        return role in self._role_enums

    def has_any_role(self, roles: List[SecurityRoles]) -> bool:
        """
        Check if the user has any of the specified roles.

        Args:
            roles: List of SecurityRoles enum values to check

        Returns:
            True if the user has at least one of the roles, False otherwise
        """
        return any(role in self._role_enums for role in roles)

    def has_all_roles(self, roles: List[SecurityRoles]) -> bool:
        """
        Check if the user has all of the specified roles.

        Args:
            roles: List of SecurityRoles enum values to check

        Returns:
            True if the user has all of the roles, False otherwise
        """
        return all(role in self._role_enums for role in roles)

    def get_roles(self) -> Set[SecurityRoles]:
        """
        Get all roles the user has as enum values.

        Returns:
            Set of SecurityRoles enum values
        """
        return self._role_enums.copy()

    def get_role_names(self) -> Set[str]:
        """
        Get all role names the user has as strings.

        Returns:
            Set of role name strings
        """
        return self._role_names.copy()


def load_user_roles(db: Session, user_id: UUID) -> UserRoleCache:
    """
    Load all security roles for a user from the database.

    This should be called at login time to populate the user's role cache.

    Args:
        db: Database session
        user_id: UUID of the user

    Returns:
        UserRoleCache object containing the user's roles
    """
    # Query all role IDs for the user
    user_role_ids = (
        db.query(UserSecurityRole.role_id)
        .filter(UserSecurityRole.user_id == user_id)
        .all()
    )

    role_ids = [role_id for (role_id,) in user_role_ids]

    if not role_ids:
        # User has no roles
        return UserRoleCache(user_id, set())

    # Get the role names for these IDs
    roles = db.query(SecurityRole.name).filter(SecurityRole.id.in_(role_ids)).all()

    role_names = {role_name for (role_name,) in roles}

    return UserRoleCache(user_id, role_names)


def check_user_has_role(db: Session, user_id: UUID, role: SecurityRoles) -> bool:
    """
    Check if a user has a specific security role.

    This is a direct database query - prefer using UserRoleCache.has_role()
    for better performance when checking multiple roles.

    Args:
        db: Database session
        user_id: UUID of the user
        role: SecurityRoles enum value to check

    Returns:
        True if the user has the role, False otherwise
    """
    # First, find the role ID for the given role name
    role_record = (
        db.query(SecurityRole.id).filter(SecurityRole.name == role.value).first()
    )

    if not role_record:
        # Role doesn't exist in database
        return False

    role_id = role_record[0]

    # Check if user has this role
    user_has_role = (
        db.query(UserSecurityRole)
        .filter(
            UserSecurityRole.user_id == user_id, UserSecurityRole.role_id == role_id
        )
        .first()
    ) is not None

    return user_has_role
