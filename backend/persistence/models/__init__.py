# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Models package for SysManage persistence layer.

This package splits the models into logical groups for better maintainability.
All models are re-exported here for backward compatibility.
"""

# Re-export all models for backward compatibility
from .access_groups import *
from .advisor import *
from .advisory import *
from .threat_model import *
from .asset_discovery import *
from .auto_updates import *
from .kernel_hygiene import *
from .malware import *
from .airgap import *
from .airgap_bundle import *
from .api_key import *
from .audit_chain_marker import *
from .child_host import *
from .config_fleet import *
from .config_management import *
from .content_lifecycle import *
from .core import *
from .custom_metric import *
from .dynamic_secrets import *
from .external_idp import *
from .federation import *
from .federation_nonce import *
from .gpg_key import *
from .grafana_integration import *
from .graylog_attachment import *
from .graylog_integration import *
from .hardware import *
from .hardware_health import *
from .machine import *
from .clock import *
from .compliance_evidence import *
from .backups import *
from .cloud_backup import *
from .backup_offsite import *
from .backup_recovery import *
from .backup_quota import *
from .backup_gone import *
from .backup_tenant_key import *
from .backup_key_host import *
from .host_certificate import *
from .host_role import *
from .logging_config import *
from .maintenance_windows import *
from .mfa import *
from .passkey import *
from .operations import *
from .os_lifecycle import *
from .package_compliance import *
from .processes import *
from .proplus import *
from .provisioning import *
from .query_pack import *
from .file_watch import *
from .fleet_four_eyes import *
from .automation_records import *
from .report_branding import *
from .repository_mirroring import *
from .script_run_approval import *
from .secret import *
from .server_configuration import *
from .software import *
from .tenancy import *
from .upgrade_profiles import *
from .volume_owner import *

__all__ = [
    # A Mac's volume owner credential, password in OpenBAO only (2026-12-20)
    "HostVolumeOwner",
    # Four-eyes for fleet-wide power (28.5)
    "FleetCommandLedger",
    "FleetScheduleApproval",
    # Script-run approvals of the automation engine (28.5)
    "ScriptRunApproval",
    # The automation engine's scripts, runs and schedules (28.5, 2026-12-21)
    "AutomationScript",
    "AutomationScriptVersion",
    "AutomationExecution",
    "AutomationSchedule",
    "AutomationSecretDelete",
    # Core models
    "BearerToken",
    "Host",
    "User",
    "generate_secure_host_token",
    # API keys (Phase 13.2)
    "ApiKey",
    # Server-wide configuration singleton
    "ServerConfiguration",
    # Hardware models
    "StorageDevice",
    "NetworkInterface",
    # Software models
    "SoftwarePackage",
    "PackageUpdate",
    "AvailablePackage",
    "SoftwareInstallationLog",
    "InstallationRequest",
    "InstallationPackage",
    "ThirdPartyRepository",
    "AntivirusDefault",
    "AntivirusStatus",
    "CommercialAntivirusStatus",
    "FirewallStatus",
    # Process management models (Phase 13.3)
    "HostProcess",
    # Logging configuration (Phase 13.3)
    "LoggingSetting",
    # Maintenance windows (Phase 14.2)
    "MaintenanceWindow",
    "MaintenanceWindowScope",
    "MaintenanceOverride",
    # Advisory / errata management (Phase 14.1)
    "SharedAdvisory",
    "SharedAdvisoryPackage",
    "SharedAdvisoryCve",
    "AdvisoryIngestionLog",
    "AdvisoryRefreshSettings",
    "HostApplicableAdvisory",
    # OS lifecycle / release-upgrade (Phase 14.3)
    "SharedOsLifecycle",
    "OsLifecycleIngestionLog",
    "ReleaseUpgradeJob",
    # User management models
    "UserAccount",
    "UserGroup",
    "UserGroupMembership",
    # Operations models
    "UpdateExecutionLog",
    "MessageQueue",
    "QueueMetrics",
    "SavedScript",
    "ConfigProfile",
    "ConfigProfileAssignment",
    "ConfigDriftFinding",
    "ConfigProfileRun",
    "ConfigProfileVersion",
    "ConfigRemediationRule",
    "ConfigInventory",
    "ConfigInventoryMember",
    "ConfigJob",
    "ConfigJobTarget",
    "ConfigJobTemplate",
    "ScriptExecutionLog",
    "DiagnosticReport",
    # Organization models
    "Tag",
    "HostTag",
    "PasswordResetToken",
    "UbuntuProInfo",
    "UbuntuProService",
    "UbuntuProSettings",
    # Secret models
    "Secret",
    # GPG key management models
    "GpgKey",
    "GpgKeyAssignment",
    # Custom metrics & graphs models (Pro+ observability_engine -- Slice 1)
    "CustomMetric",
    "CustomMetricTag",
    "CustomMetricSample",
    # Certificate models
    "HostCertificate",
    # Role models
    "HostRole",
    # Grafana integration models
    "GrafanaIntegrationSettings",
    # Graylog integration models
    "GraylogIntegrationSettings",
    "GraylogAttachment",
    # Security role models
    "SecurityRoleGroup",
    "SecurityRole",
    "UserSecurityRole",
    "UserInvitation",
    # User preference models
    "UserDataGridColumnPreference",
    "UserDashboardCardPreference",
    # Audit models
    "AuditLog",
    "AuditChainMarker",
    # Default repository models
    "DefaultRepository",
    # Firewall role models
    "FirewallRole",
    "FirewallRoleOpenPort",
    "HostFirewallRole",
    # Enabled package manager models
    "EnabledPackageManager",
    # Child host models
    "HostChild",
    "ChildHost",
    "ChildHostDistribution",
    "RebootOrchestration",
    # Pro+ models
    "ProPlusLicense",
    "ProPlusLicenseValidationLog",
    "ProPlusModuleCache",
    "ProPlusPluginCache",
    "HostHealthAnalysis",
    # Vulnerability tracking models
    "Vulnerability",
    "PackageVulnerability",
    "HostVulnerabilityScan",
    "HostVulnerabilityFinding",
    "VulnerabilityIngestionLog",
    "CveRefreshSettings",
    # Compliance models
    "ComplianceProfile",
    "HostComplianceScan",
    # Alerting models
    "NotificationChannel",
    "AlertRule",
    "AlertRuleNotificationChannel",
    "Alert",
    # Scheduled report models
    "ScheduledReport",
    "ScheduledReportChannel",
    # Audit retention models
    "AuditRetentionPolicy",
    "AuditLogArchive",
    # Secret versioning and rotation models
    "SecretVersion",
    "RotationSchedule",
    # Access group / registration key models (Phase 8.1)
    "AccessGroup",
    "RegistrationKey",
    "HostAccessGroup",
    "UserAccessGroup",
    "generate_registration_key",
    # Upgrade-profile model (Phase 8.2)
    "UpgradeProfile",
    # Package-compliance models (Phase 8.3)
    "PackageProfile",
    "PackageProfileConstraint",
    "HostPackageComplianceStatus",
    # Report templates + branding (Phase 8.7)
    "ReportBranding",
    "ReportTemplate",
    "SINGLETON_BRANDING_ID",
    # Provisioning (Phase 18.1)
    "ComputeResource",
    "ProvisioningTemplate",
    "ProvisioningJob",
    "COMPUTE_PROVIDER_KINDS",
    "PROVISIONING_TEMPLATE_KINDS",
    # Multi-factor authentication (Phase 10.3)
    "UserMfaEnrollment",
    "MfaSettings",
    "MfaEmailChallenge",
    "SINGLETON_MFA_SETTINGS_ID",
    # Passkeys (WebAuthn / FIDO2)
    "UserPasskey",
    "WebAuthnChallenge",
    "UserPasskeyPreference",
    "PURPOSE_REGISTER",
    "PURPOSE_SECOND_FACTOR",
    "PURPOSE_PASSWORDLESS",
    # Repository mirroring (Phase 10.4)
    "MirrorRepository",
    "MirrorSnapshot",
    "MirrorSnapContent",
    "MirrorImageContent",
    "MirrorSettings",
    "MirrorSetupStatus",
    "MirrorPlatformConfig",
    "MirrorKnownVersion",
    "HostDefaultMirror",
    "SINGLETON_MIRROR_SETTINGS_ID",
    # External Identity Providers (Phase 10.5)
    "ExternalIdpProvider",
    "IdpRoleMapping",
    "ExternalIdpSettings",
    "SsoPendingState",
    "SINGLETON_IDP_SETTINGS_ID",
    # Multi-site federation (Phase 12.6)
    "FederationSite",
    "FederationRequestNonce",
    "FederationHostDirectory",
    "FederationHostRollup",
    "FederationComplianceRollup",
    "FederationVulnerabilityRollup",
    "FederationBackupRollup",
    "FederationPolicy",
    "FederationPolicyAssignment",
    "FederationDispatchedCommand",
    "FederationAuditLog",
    "FederationAlert",
    "FederationAlertConfig",
    "FederationSiteSyncEvent",
    "FederationSecretLease",
    "FederationReceivedSecretLease",
    "FederationCoordinator",
    "SINGLETON_FEDERATION_ALERT_CONFIG_ID",
    "FederationSyncQueue",
    "FederationReceivedPolicy",
    "FederationReceivedCommand",
    "SINGLETON_FEDERATION_COORDINATOR_ID",
    # Air-gap install bundles (multi-OS ISO builder)
    "AirGapBundle",
    "BUNDLE_PRODUCT_SERVER",
    "BUNDLE_PRODUCT_AGENT",
    "BUNDLE_PRODUCTS",
    "BUNDLE_STATUS_QUEUED",
    "BUNDLE_STATUS_BUILDING",
    "BUNDLE_STATUS_READY",
    "BUNDLE_STATUS_FAILED",
    "BUNDLE_STATUSES",
    # Dynamic secret leases (Phase 8.7)
    "DynamicSecretLease",
    "LEASE_ACTIVE",
    "LEASE_REVOKED",
    "LEASE_EXPIRED",
    "LEASE_FAILED",
    "LEASE_STATUSES",
    "LEASE_KINDS",
    "LEASE_KIND_DATABASE",
    "LEASE_KIND_SSH",
    "LEASE_KIND_TOKEN",
    # Multi-tenancy control-plane / registry (Phase 13.1.A)
    "RegistryTenant",
    "RegistryUser",
    "RegistryUserTenantGrant",
    "RegistryTenantPlacement",
    "RegistryTenantEmailDomain",
    "RegistryTenantDbVersion",
    "RegistryEnrollmentToken",
    "RegistryHostTenant",
    "RegistryBackupPool",
    "RegistryBackupPoolTenant",
    "TENANT_TIER_SILO",
    "TENANT_TIER_POOL",
    "TENANT_TIERS",
    "TENANT_STATUS_ACTIVE",
    "TENANT_STATUS_SUSPENDED",
    "TENANT_STATUS_PROVISIONING",
    "TENANT_STATUSES",
]

# Alias for Cython modules that reference ChildHost instead of HostChild
ChildHost = HostChild
