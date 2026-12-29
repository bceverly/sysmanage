# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Core models for SysManage - Host, User, and authentication related models.
"""

import secrets
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    false,
)
from sqlalchemy.dialects.postgresql import JSON, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.types import TypeDecorator

from backend.persistence.db import Base

# Constants for commonly used values
CASCADE_DELETE_ORPHAN = "all, delete-orphan"
USER_ID_FK = "user.id"


class GUID(TypeDecorator):  # pylint: disable=too-many-ancestors
    """
    Platform-independent GUID type.
    Uses PostgreSQL's UUID type when available, otherwise stores as string.
    """

    impl = String
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(UUID(as_uuid=True))
        return dialect.type_descriptor(String(36))

    def process_bind_param(self, value, dialect):
        if value is None:
            return value
        if dialect.name == "postgresql":
            return str(value) if not isinstance(value, uuid.UUID) else value
        return str(value)

    def process_result_value(self, value, dialect):
        if value is None:
            return value
        if not isinstance(value, uuid.UUID):
            return uuid.UUID(value)
        return value

    def process_literal_param(self, value, dialect):
        """Process literal parameter for inline SQL compilation."""
        if value is None:
            return None
        return str(value)

    @property
    def python_type(self):
        return uuid.UUID


def generate_secure_host_token() -> str:
    """
    Generate a cryptographically secure host token.

    Uses a combination of UUID4 and additional entropy for maximum security.
    Format: <uuid4>-<8-random-hex-bytes>
    Example: 550e8400-e29b-41d4-a716-446655440000-a1b2c3d4e5f6g7h8
    """
    # Generate a UUID4 for uniqueness and structure
    token_uuid = str(uuid.uuid4())

    # Add additional entropy for security
    additional_entropy = secrets.token_hex(8)

    return f"{token_uuid}-{additional_entropy}"


class BearerToken(Base):
    """
    Bearer token model for agent authentication.
    """

    __tablename__ = "bearer_token"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    token = Column(String(256), unique=True, nullable=False)
    created_at = Column(DateTime, nullable=False)


class Host(Base):
    """
    This class holds the object mapping for the host table in the
    PostgreSQL database.
    """

    __tablename__ = "host"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4, index=True)
    active = Column(Boolean, unique=False, index=False)
    fqdn = Column(String, index=True)
    ipv4 = Column(String)
    ipv6 = Column(String)
    host_token = Column(String(256), nullable=True, unique=True)
    # Phase 22.0: once the host's agent proves it keeps its token, the legacy
    # id-only identity is refused for it (backend/security/agent_identity.py).
    requires_host_token = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    # Phase 22: SHA-256 of the nonce the agent registered with.  A retry with
    # the same nonce gets the id and token again (its first reply may have
    # been lost); cleared once the agent proves its token.
    registration_nonce_hash = Column(String(64), nullable=True)
    # "Allow re-enroll" (q113reenroll): SHA-256 of a one-time code that lets
    # an agent with no credential (a rebuilt host) take over this record.
    reenroll_code_hash = Column(String(64), nullable=True)
    reenroll_code_expires_at = Column(DateTime, nullable=True)
    reenroll_code_by = Column(String(255), nullable=True)
    last_access = Column(DateTime)
    status = Column(String(20), nullable=False, server_default="up")
    approval_status = Column(String(20), nullable=False, server_default="pending")
    client_certificate = Column(Text, nullable=True)
    certificate_serial = Column(String(64), nullable=True)
    certificate_issued_at = Column(DateTime, nullable=True)
    # Agent mutual TLS (25.10): expiry for the Hosts list, the last time a
    # connection presented a valid certificate, and the serial a renewal
    # replaced (accepted for a day).
    certificate_expires_at = Column(DateTime, nullable=True)
    certificate_last_presented_at = Column(DateTime, nullable=True)
    previous_certificate_serial = Column(String(64), nullable=True)
    # Why this host's agent connections are being refused (q182certrefusal):
    # the agent_mtls verdict and when it was last recorded; cleared by the
    # next accepted connection.
    certificate_refused_reason = Column(String(32), nullable=True)
    certificate_refused_at = Column(DateTime, nullable=True)

    # OS Version fields
    platform = Column(String(50), nullable=True)
    platform_release = Column(String(100), nullable=True)
    platform_version = Column(Text, nullable=True)
    machine_architecture = Column(String(50), nullable=True)
    processor = Column(String(100), nullable=True)
    timezone = Column(String(100), nullable=True)
    os_details = Column(Text, nullable=True)
    os_version_updated_at = Column(DateTime, nullable=True)

    # Fingerprint of the available-packages catalog this host last delivered
    # (sha256 of manager/name/version, computed agent-side).  The server hands
    # it back in the `collect_available_packages` command so the agent can skip
    # transmitting a catalog the server already holds -- ~89k packages, ~11 MB,
    # per cycle per host, almost never changed.  NULL means "we have nothing
    # from this host", which makes the agent send unconditionally.
    available_packages_fingerprint = Column(String(64), nullable=True)
    available_packages_fingerprint_at = Column(DateTime, nullable=True)

    # FIPS compliance mode (Phase 14.4). Detection ("is FIPS on?") is reported
    # by every agent (OSS); enable/disable is Enterprise-gated (FIPS_MODE).
    # fips_status: "enabled" | "available" | "disabled" | "not_applicable".
    fips_status = Column(String(20), nullable=True)
    fips_enabled = Column(Boolean, nullable=True)
    fips_available = Column(Boolean, nullable=True)
    fips_kernel_enforced = Column(Boolean, nullable=True)
    fips_vendor = Column(String(50), nullable=True)  # ubuntu-pro | rhel | windows | ...
    fips_package_version = Column(String(100), nullable=True)
    fips_updated_at = Column(DateTime, nullable=True)

    # Image-mode (bootc / rpm-ostree / OSTree) host state (Phase 17.3).
    # Detection ("is this an image-mode host + which deployment is booted?") is
    # reported by every agent (OSS, rides os_version_update); stage/apply/rollback
    # of the image is Enterprise-gated (image_mode_manage / image_mode_engine).
    is_image_mode = Column(Boolean, nullable=False, server_default="0")
    image_backend = Column(String(20), nullable=True)  # bootc | rpm-ostree
    booted_image_ref = Column(String(255), nullable=True)
    booted_image_digest = Column(String(80), nullable=True)  # sha256:<hex>
    staged_image_ref = Column(String(255), nullable=True)
    staged_image_digest = Column(String(80), nullable=True)
    rollback_available = Column(Boolean, nullable=True)
    image_mode_updated_at = Column(DateTime, nullable=True)

    # Hardware inventory fields
    cpu_vendor = Column(String(100), nullable=True)
    cpu_model = Column(String(200), nullable=True)
    cpu_cores = Column(Integer, nullable=True)
    cpu_threads = Column(Integer, nullable=True)
    cpu_frequency_mhz = Column(Integer, nullable=True)
    memory_total_mb = Column(BigInteger, nullable=True)
    # Counted with memory against the antivirus memory floor (q108avswap).
    swap_total_mb = Column(BigInteger, nullable=True)
    storage_details = Column(Text, nullable=True)
    network_details = Column(Text, nullable=True)
    hardware_details = Column(Text, nullable=True)
    hardware_updated_at = Column(DateTime, nullable=True)

    # Software inventory fields
    software_updated_at = Column(DateTime, nullable=True)
    # When a report last ADDED or REMOVED software rows (migration
    # q168swchanged); software_updated_at is when the host last reported.
    software_changed_at = Column(DateTime, nullable=True)

    # When update detection last REPORTED (migration q5updatesat).  Pending
    # updates are replaced wholesale on every report, so without this "checked,
    # nothing pending" and "never checked" were both zero rows -- and an
    # OpenBSD errata verdict read an unchecked host as fully patched.
    updates_updated_at = Column(DateTime, nullable=True)

    # User access data timestamp
    user_access_updated_at = Column(DateTime, nullable=True)

    # Diagnostics request tracking
    diagnostics_requested_at = Column(DateTime, nullable=True)
    diagnostics_request_status = Column(String(50), nullable=True)

    # Update management fields
    reboot_required = Column(Boolean, nullable=False, default=False)
    reboot_required_reason = Column(String(255), nullable=True)
    reboot_required_updated_at = Column(DateTime, nullable=True)
    # Package manager needs repair (q88pmrepair, 2026-11-13): an interrupted
    # dpkg failed every update while the host looked healthy.
    package_manager_name = Column(String(16), nullable=True)
    package_manager_needs_repair = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    package_manager_repair_reason = Column(String(255), nullable=True)
    package_manager_repairable = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    package_manager_checked_at = Column(DateTime, nullable=True)
    # Not safe to reboot (q98rebootunsafe, 2026-11-19): a kernel / initramfs
    # package is part-way installed, or a kernel has no initramfs -- three
    # production hosts were one reboot from not booting.  Every reboot path
    # refuses while it is set; the agent checks again before rebooting.
    reboot_unsafe = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    reboot_unsafe_reason = Column(String(255), nullable=True)
    # The host's fullest local filesystem (q104diskspace, 2026-11-20): a
    # production host sat at 96-99 % for days with nothing said, until an
    # update ran out of room part-way.  Kept whatever the license.
    disk_used_percent = Column(Float, nullable=True)
    disk_fullest_mount = Column(String(255), nullable=True)
    disk_available_bytes = Column(BigInteger, nullable=True)
    disk_checked_at = Column(DateTime, nullable=True)
    # A filesystem too small to take an update (q124updatefloor, 2026-12-01).
    disk_update_short_mount = Column(String(255), nullable=True)
    disk_update_short_free = Column(BigInteger, nullable=True)
    disk_update_short_need = Column(BigInteger, nullable=True)
    # A reboot stops at a disk passphrase prompt (q125bootunlock, 2026-12-01).
    boot_unlock_required = Column(Boolean, nullable=True)
    boot_unlock_method = Column(String(32), nullable=True)
    boot_unlock_checked_at = Column(DateTime, nullable=True)
    # Every enabled package source the host installs from (apt / dnf / zypper,
    # JSON), as its agent reports them: a restore drill's sandbox copy may
    # reach these and nothing else (27.2, q130pkgsources).  NULL: never sent.
    package_sources = Column(Text, nullable=True)
    package_sources_at = Column(DateTime, nullable=True)
    # Automatic Ubuntu Pro attach, handled once (q90proautoattach).
    ubuntu_pro_auto_attach_at = Column(DateTime, nullable=True)
    # The last Ubuntu Pro attach failed: when, and the agent's error; both
    # NULL once an attach succeeds or Pro reports attached (q185proattachfail).
    ubuntu_pro_attach_failed_at = Column(DateTime, nullable=True)
    ubuntu_pro_attach_error = Column(String(1000), nullable=True)
    # Automatic updates (26.1, q94autoupdate): a host that must never be
    # patched unattended, whatever policy covers it; and when it last booted
    # (from the heartbeat), which tells a reboot that came back from an agent
    # that never stopped.
    auto_update_opt_out = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    auto_update_opt_out_reason = Column(String(1000), nullable=True)
    boot_time = Column(DateTime, nullable=True)
    # What the agent is running for the server and what waits behind it
    # (JSON, from the heartbeat): the Updates page's "Waiting" pill.
    agent_activity = Column(Text, nullable=True)
    agent_activity_at = Column(DateTime, nullable=True)
    # Post-quantum (28.18): the key exchange nginx negotiated on the agent's
    # connection, as the agent relays it, and the agent's TLS library.
    tls_group = Column(String(64), nullable=True)
    tls_library = Column(String(128), nullable=True)
    # ROADMAP 28.23: "authenticated" when the agent's live connection runs the
    # post-quantum channel, "none" when it does not -- the server's own
    # knowledge of the connection, never the agent's claim.
    pq_channel = Column(String(16), nullable=True)
    # ROADMAP 28.4: the agent's own ML-DSA-87 public key (base64), recorded
    # from its first valid proof; /agent/auth then needs a proof from it.
    agent_pq_key = Column(Text, nullable=True)

    # Agent privilege status
    is_agent_privileged = Column(Boolean, nullable=True, default=False)

    # Agent version (reported via heartbeat/registration)
    agent_version = Column(String(50), nullable=True)

    # Script execution permission
    script_execution_enabled = Column(Boolean, nullable=False, default=False)
    # The agent runs only approved scripts (its require_approval setting).
    script_approval_required = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    # Available shells on the host (JSON)
    enabled_shells = Column(Text, nullable=True)

    # Phase 19 agent capability advertisement (JSON).  ``agent_capabilities``
    # is the whole report the agent sent -- schema_version, the supported
    # capability GROUPS the UI shows, the exact command types the dispatch gate
    # reads, and any unavailable/partial groups with a machine-readable reason.
    # Stored verbatim (sorted keys) rather than shredded into columns so a newer
    # agent can add capabilities without a server migration; the server ignores
    # groups it does not recognize.  Mirrors how a federated site's
    # ``capabilities_json`` is ingested.
    #
    # NULL means "never told us" -- an older agent, or one whose report could not
    # be built.  That is deliberately NOT the same as "limited": a host we know
    # nothing about must not be flagged as reduced, and must not have its
    # commands gated.
    agent_capabilities = Column(Text, nullable=True)
    # True when the advertised command set is a strict SUBSET of the baseline.
    # Denormalized from the JSON above so the hosts list can filter/sort on it
    # without parsing every row.
    # server_default as well as default: rows inserted with RAW SQL (some
    # tests, and any hand-written migration/backfill) bypass the ORM default
    # entirely, and a NOT NULL column with no DB-level default then fails the
    # insert.  Caught by test_get_client_certificate_host_not_approved.
    agent_capabilities_limited = Column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    agent_capabilities_updated_at = Column(DateTime, nullable=True)
    # The restate and restate-proxy this host runs, from its heartbeat and
    # Request Host Data (q133, 2026-12-04); NULL when not installed.
    restate_version = Column(String(64), nullable=True)
    restate_proxy_version = Column(String(64), nullable=True)

    # Virtualization capabilities (JSON - list of supported types like ["wsl", "hyperv"])
    virtualization_types = Column(Text, nullable=True)
    # Detailed virtualization capabilities (JSON - dict with per-type info)
    virtualization_capabilities = Column(Text, nullable=True)
    # When virtualization info was last updated
    virtualization_updated_at = Column(DateTime, nullable=True)

    # Parent host reference for child hosts (WSL instances, VMs, containers)
    # NULL for standalone hosts, populated for child hosts
    parent_host_id = Column(GUID(), nullable=True, index=True)

    # Phase 18.1 S4 -- federation site placement.  A SOFT reference to
    # ``federation_sites.id`` (coordinator-scoped; no cross-partition FK).  Set
    # at registration when an enrollment token (or, later, a registration key)
    # carries a site; NULL for hosts not assigned to a site.
    site_id = Column(GUID(), nullable=True, index=True)

    # Phase 23.2 -- the machine this OS runs on (a SOFT reference to
    # ``machine.id``; see models/machine.py) and the hardware identity this
    # host reported, kept per host so a disagreement between the OSes on one
    # machine stays visible.  ``hw_identity_status`` is the agent's per-source
    # JSON (ran / absent / unprivileged / failed / placeholder): a host with no
    # identity says WHY.
    machine_id = Column(GUID(), nullable=True, index=True)
    hw_match_key = Column(String(36), nullable=True, index=True)
    hw_system_uuid = Column(String(36), nullable=True)
    hw_system_serial = Column(String(255), nullable=True)
    hw_board_serial = Column(String(255), nullable=True)
    hw_identity_status = Column(Text, nullable=True)
    hw_identity_updated_at = Column(DateTime, nullable=True)
    # A link that needs an admin's decision instead of being made silently: the
    # machine it collided with, and why ("virtual_clone", "serial_mismatch").
    machine_conflict_id = Column(GUID(), nullable=True)
    machine_conflict_reason = Column(String(32), nullable=True)

    # Phase 23.3 -- this host's clock.  ``clock_*`` is the SERVER's own
    # measurement (median of recent NTP-style samples from timestamped
    # heartbeats; ``clock_method`` "exchange", or "timestamp" for a host so far
    # off its messages are refused -- coarse, but never "unmeasured").
    # ``time_*`` is what the host's own time service CLAIMS.  Offsets are host
    # minus server, in ms: positive means the host is ahead.
    clock_offset_ms = Column(Float, nullable=True)
    clock_rtt_ms = Column(Float, nullable=True)
    clock_samples = Column(Integer, nullable=True)
    clock_method = Column(String(16), nullable=True)
    clock_measured_at = Column(DateTime, nullable=True)
    time_service = Column(String(16), nullable=True)
    time_service_running = Column(Boolean, nullable=True)
    time_synchronized = Column(Boolean, nullable=True)
    time_source = Column(String(255), nullable=True)
    time_stratum = Column(Integer, nullable=True)
    time_reported_offset_ms = Column(Float, nullable=True)
    time_status_at = Column(DateTime, nullable=True)
    # Phase 23.3 S5b: how the service is configured -- the NTP servers it is
    # set to use (JSON list), enabled at boot, the real unit name and file.
    time_configured_servers = Column(Text, nullable=True)
    time_service_enabled = Column(Boolean, nullable=True)
    time_service_unit = Column(String(64), nullable=True)
    time_config_path = Column(String(255), nullable=True)

    # Phase 23.1 S2: hardware health -- the worst state of the host's
    # components as last reported (ok / warning / failed / unknown; NULL =
    # never reported), when, and each source's status (JSON list: which
    # sources ran, are absent, or failed).  Components: hardware_component.
    hardware_state = Column(String(16), nullable=True)
    hardware_reported_at = Column(DateTime, nullable=True)
    hardware_sources = Column(Text, nullable=True)
    # The host's own temperature warning limit (C), replacing each sensor's
    # device "high" limit; NULL = judge by the hardware's own.  2026-10-19.
    hardware_temp_warning_c = Column(Float, nullable=True)

    # Phase 12.7: Public IP + GeoLite2 geo-location.
    #
    # ``public_ip`` is the address the server sees the agent connect from
    # (services/host_public_address.py, 2026-12-14); agents ask no third
    # party for it.  It is re-resolved via GeoLite2 only when it changes;
    # the ipapi.co fallback is off unless an admin turns it on; opt-out via
    # the ``no_geo_track`` tag.
    public_ip = Column(String(45), nullable=True)
    public_ip_resolved_at = Column(DateTime, nullable=True)
    geo_country_code = Column(String(2), nullable=True)
    geo_subdivision_code = Column(String(10), nullable=True)
    geo_city = Column(String(200), nullable=True)
    geo_latitude = Column(Float, nullable=True)
    geo_longitude = Column(Float, nullable=True)

    # Relationships
    tags = relationship(
        "Tag", secondary="host_tags", back_populates="hosts", lazy="dynamic"
    )
    # All of these children have ``host_id`` declared ``nullable=False`` with
    # ``ondelete=CASCADE`` at the FK level.  Without an ORM cascade, SQLAlchemy
    # emits ``UPDATE ... SET host_id=NULL`` on the parent flush, which violates
    # the NOT NULL constraint and rolls back the whole DELETE with a 500.
    package_updates = relationship(
        "PackageUpdate", back_populates="host", cascade=CASCADE_DELETE_ORPHAN
    )
    software_installation_logs = relationship(
        "SoftwareInstallationLog",
        back_populates="host",
        cascade=CASCADE_DELETE_ORPHAN,
    )
    software_packages = relationship(
        "SoftwarePackage", back_populates="host", cascade=CASCADE_DELETE_ORPHAN
    )
    third_party_repositories = relationship(
        "ThirdPartyRepository",
        back_populates="host",
        cascade=CASCADE_DELETE_ORPHAN,
    )
    config_profile_runs = relationship(
        "ConfigProfileRun",
        back_populates="host",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    antivirus_status = relationship(
        "AntivirusStatus",
        back_populates="host",
        uselist=False,
        cascade=CASCADE_DELETE_ORPHAN,
    )
    # Every commercial product the host runs (2026-12-02: a host can run
    # several -- Defender passive beside CrowdStrike), in the agent's order;
    # ``commercial_antivirus_status`` is the first of them (read-only), for
    # the callers that show one.
    commercial_antivirus_products = relationship(
        "CommercialAntivirusStatus",
        back_populates="host",
        order_by="CommercialAntivirusStatus.position",
        cascade=CASCADE_DELETE_ORPHAN,
    )
    commercial_antivirus_status = relationship(
        "CommercialAntivirusStatus",
        primaryjoin="and_(Host.id == foreign(CommercialAntivirusStatus.host_id), "
        "CommercialAntivirusStatus.position == 0)",
        uselist=False,
        viewonly=True,
    )
    firewall_status = relationship(
        "FirewallStatus",
        back_populates="host",
        uselist=False,
        cascade=CASCADE_DELETE_ORPHAN,
    )
    user_accounts = relationship(
        "UserAccount", back_populates="host", cascade=CASCADE_DELETE_ORPHAN
    )
    user_groups = relationship(
        "UserGroup", back_populates="host", cascade=CASCADE_DELETE_ORPHAN
    )
    certificates = relationship(
        "HostCertificate", back_populates="host", cascade=CASCADE_DELETE_ORPHAN
    )
    roles = relationship(
        "HostRole", back_populates="host", cascade=CASCADE_DELETE_ORPHAN
    )
    grafana_integration = relationship(
        "GrafanaIntegrationSettings",
        back_populates="host",
        uselist=False,
        cascade=CASCADE_DELETE_ORPHAN,
    )
    graylog_integration = relationship(
        "GraylogIntegrationSettings",
        back_populates="host",
        uselist=False,
        cascade=CASCADE_DELETE_ORPHAN,
    )
    graylog_attachment = relationship(
        "GraylogAttachment",
        back_populates="host",
        uselist=False,
        cascade=CASCADE_DELETE_ORPHAN,
    )
    firewall_roles = relationship(
        "HostFirewallRole", back_populates="host", cascade=CASCADE_DELETE_ORPHAN
    )

    def __repr__(self):
        return f"<Host(id={self.id}, fqdn='{self.fqdn}', active={self.active})>"


class User(Base):
    """
    This class holds the object mapping for the user table in the
    PostgreSQL database.
    """

    __tablename__ = "user"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4, index=True)
    active = Column(Boolean, unique=False, index=False)
    userid = Column(String, unique=True, index=True)
    hashed_password = Column(String)
    last_access = Column(DateTime, nullable=True)
    is_locked = Column(Boolean, nullable=False, default=False)
    failed_login_attempts = Column(Integer, nullable=False, default=0)
    locked_at = Column(DateTime, nullable=True)
    # Set by an administrator's Lock User (q158rolekeychain): such a lock also
    # stops the account's API keys; a lockout from failed sign-ins does not.
    # A server default only, so code inserting users at an older revision
    # (migration tests) does not name a column that is not there yet.
    locked_by_admin = Column(Boolean, nullable=False, server_default=false())
    first_name = Column(String(100), nullable=True)
    last_name = Column(String(100), nullable=True)
    profile_image = Column(LargeBinary, nullable=True)
    profile_image_type = Column(String(10), nullable=True)
    profile_image_uploaded_at = Column(DateTime, nullable=True)
    is_admin = Column(Boolean, nullable=False, default=False)
    last_login_at = Column(DateTime, nullable=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    # External IdP linkage (Phase 10.5 / 13.1.E).  When set, this local account
    # is authenticated by an external provider (LDAP/OIDC/SAML) instead of by
    # Argon2: ``external_idp_provider_id`` is a SOFT reference to
    # ``external_idp_provider.id`` and ``external_subject`` is the stable
    # per-user identifier the IdP returns (OIDC ``sub`` / SAML NameID).  Both
    # NULL for a normal password account.
    external_idp_provider_id = Column(GUID(), nullable=True, index=True)
    external_subject = Column(String(500), nullable=True)

    # Sticky last-selected tenant (Phase 13 convenience).  A SOFT reference to
    # ``registry_tenant.id`` (cross-partition -- no FK).  Written whenever the
    # user switches tenants and populated on first login, so a multi-tenant user
    # lands back in the tenant they usually work in; NULL for single-tenant /
    # non-multi-tenant users.  Validated against a live grant before use.
    last_tenant_id = Column(GUID(), nullable=True)

    # The language the user last used the UI in (a shipped locale code such
    # as "de" or "zh_CN"), so mail the server sends them outside a request
    # (backup notices, an administrator's invitation resend) is in that
    # language.  Written by backend/services/user_language.py when a
    # signed-in request carries a different supported language; NULL until
    # then, which means the server's language.
    preferred_language = Column(String(16), nullable=True)

    # Every session token issued before this moment (its ``iat``) is refused
    # (backend/auth/session_state.py): set on a password change or reset, an
    # administrator disabling, locking or renaming the account, and an MFA
    # reset.  NULL means no revocation has happened yet.
    sessions_valid_after = Column(DateTime, nullable=True)

    # Relationships
    security_roles = relationship(
        "SecurityRole",
        secondary="user_security_roles",
        primaryjoin="User.id == UserSecurityRole.user_id",
        secondaryjoin="SecurityRole.id == UserSecurityRole.role_id",
        back_populates="users",
    )
    dashboard_card_preferences = relationship(
        "UserDashboardCardPreference",
        back_populates="user",
        cascade=CASCADE_DELETE_ORPHAN,
    )

    # Runtime role cache (not stored in database)
    _role_cache = None

    def load_role_cache(self, db_session):
        """
        Load security roles into cache for quick permission checking.

        This should be called after user authentication to populate the role cache.

        Args:
            db_session: SQLAlchemy database session
        """
        from backend.security.roles import load_user_roles

        self._role_cache = load_user_roles(db_session, self.id)

    def has_role(self, role):
        """
        Check if user has a specific security role.

        Args:
            role: SecurityRoles enum value

        Returns:
            True if user has the role, False otherwise

        Note:
            load_role_cache() must be called first, otherwise this returns False.
        """
        if self._role_cache is None:
            return False

        granted = self._role_cache.has_role(role)
        if granted:
            # Four-eyes (28.5): a per-host request held by the rate-based
            # hold is approved only by someone holding the roles it used.
            from backend.services.fleet_rate_hold import (  # noqa: PLC0415  pylint: disable=import-outside-toplevel
                note_role,
            )

            note_role(role)
        return granted

    def has_any_role(self, roles):
        """
        Check if user has any of the specified roles.

        Args:
            roles: List of SecurityRoles enum values

        Returns:
            True if user has at least one of the roles, False otherwise

        Note:
            load_role_cache() must be called first, otherwise this returns False.
        """
        if self._role_cache is None:
            return False

        return self._role_cache.has_any_role(roles)

    def has_all_roles(self, roles):
        """
        Check if user has all of the specified roles.

        Args:
            roles: List of SecurityRoles enum values

        Returns:
            True if user has all of the roles, False otherwise

        Note:
            load_role_cache() must be called first, otherwise this returns False.
        """
        if self._role_cache is None:
            return False

        return self._role_cache.has_all_roles(roles)

    def get_roles(self):
        """
        Get all security roles the user has.

        Returns:
            Set of SecurityRoles enum values, or empty set if cache not loaded

        Note:
            load_role_cache() must be called first to get accurate results.
        """
        if self._role_cache is None:
            return set()

        return self._role_cache.get_roles()

    def __repr__(self):
        return f"<User(id={self.id}, userid='{self.userid}', active={self.active}, is_admin={self.is_admin})>"


class SecurityRoleGroup(Base):
    """
    Security role groups for organizing permissions.
    """

    __tablename__ = "security_role_groups"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4, index=True)
    name = Column(String(100), unique=True, nullable=False, index=True)
    description = Column(Text, nullable=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )

    # Relationships
    roles = relationship(
        "SecurityRole", back_populates="group", cascade=CASCADE_DELETE_ORPHAN
    )

    def __repr__(self):
        return f"<SecurityRoleGroup(id={self.id}, name='{self.name}')>"


class SecurityRole(Base):
    """
    Security roles for fine-grained permission control.
    """

    __tablename__ = "security_roles"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4, index=True)
    name = Column(String(100), unique=True, nullable=False, index=True)
    description = Column(Text, nullable=True)
    group_id = Column(
        GUID(),
        ForeignKey("security_role_groups.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )

    # Relationships
    group = relationship("SecurityRoleGroup", back_populates="roles")
    users = relationship(
        "User",
        secondary="user_security_roles",
        primaryjoin="SecurityRole.id == UserSecurityRole.role_id",
        secondaryjoin="User.id == UserSecurityRole.user_id",
        back_populates="security_roles",
    )

    def __repr__(self):
        return f"<SecurityRole(id={self.id}, name='{self.name}', group_id={self.group_id})>"


class UserSecurityRole(Base):
    """
    Mapping table for users to security roles.
    """

    __tablename__ = "user_security_roles"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4, index=True)
    user_id = Column(
        GUID(), ForeignKey(USER_ID_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    role_id = Column(
        GUID(),
        ForeignKey("security_roles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    granted_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    granted_by = Column(
        GUID(), ForeignKey(USER_ID_FK, ondelete="SET NULL"), nullable=True
    )

    def __repr__(self):
        return f"<UserSecurityRole(user_id={self.user_id}, role_id={self.role_id})>"


class UserInvitation(Base):
    """Pending administrator invitation (Phase 13.3).

    An admin invites a person by email with a set of security roles; the
    recipient accepts via a one-time tokened link, which creates their ``User``
    account, assigns the roles, and sets their password.  Distinct from a
    password reset (no account exists yet) and from ``add_user`` (here the
    recipient self-activates and chooses their own password).
    """

    __tablename__ = "user_invitation"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4, index=True)
    email = Column(String, nullable=False, index=True)
    token = Column(String, nullable=False, unique=True, index=True)
    invited_by = Column(String, nullable=True)  # userid of the inviting admin
    is_admin = Column(Boolean, nullable=False, default=False)
    role_ids = Column(JSON, nullable=True)  # list of SecurityRole id strings to grant
    first_name = Column(String(100), nullable=True)
    last_name = Column(String(100), nullable=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    expires_at = Column(DateTime, nullable=False)
    accepted_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)

    def is_pending(self) -> bool:
        """True when the invitation can still be accepted."""
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        return (
            self.accepted_at is None
            and self.revoked_at is None
            and self.expires_at is not None
            and self.expires_at > now
        )

    def __repr__(self):
        return (
            f"<UserInvitation(email='{self.email}', "
            f"accepted={self.accepted_at is not None})>"
        )


class UserDataGridColumnPreference(Base):
    """
    User preferences for DataGrid column visibility.
    Stores which columns a user has hidden for each grid.
    """

    __tablename__ = "user_datagrid_column_preferences"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    user_id = Column(
        GUID(), ForeignKey(USER_ID_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    grid_identifier = Column(
        String(255), nullable=False, index=True
    )  # e.g., "hosts-grid", "users-grid"
    hidden_columns = Column(
        JSON, nullable=False
    )  # JSON array of hidden column field names
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )

    def __repr__(self):
        return f"<UserDataGridColumnPreference(user_id={self.user_id}, grid_identifier='{self.grid_identifier}')>"


class UserDashboardCardPreference(Base):
    """
    Store user preferences for which dashboard cards are visible.
    Each user can customize which cards appear on their dashboard.
    """

    __tablename__ = "user_dashboard_card_preference"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    user_id = Column(GUID(), ForeignKey(USER_ID_FK, ondelete="CASCADE"), nullable=False)
    card_identifier = Column(
        String(100), nullable=False
    )  # e.g., "hosts", "updates", "security", "reboot", "antivirus", "opentelemetry"
    visible = Column(Boolean, nullable=False, default=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    updated_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )

    # Relationship to user
    user = relationship("User", back_populates="dashboard_card_preferences")

    def __repr__(self):
        return f"<UserDashboardCardPreference(user_id={self.user_id}, card='{self.card_identifier}', visible={self.visible})>"


class AuditLog(Base):
    """
    Audit log model for tracking all user actions and system changes.
    Records database modifications and agent messages for compliance and troubleshooting.
    """

    __tablename__ = "audit_log"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    timestamp = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
        index=True,
    )
    user_id = Column(GUID(), nullable=True, index=True)  # Nullable for system actions
    username = Column(String(255), nullable=True)  # Denormalized for historical record
    action_type = Column(
        String(50), nullable=False, index=True
    )  # 'CREATE', 'UPDATE', 'DELETE', 'AGENT_MESSAGE'
    entity_type = Column(
        String(100), nullable=False, index=True
    )  # 'host', 'user', 'package', 'script'
    entity_id = Column(String(255), nullable=True)  # ID of the affected entity
    entity_name = Column(String(255), nullable=True)  # Denormalized name for display
    description = Column(Text, nullable=False)  # Human-readable description
    details = Column(JSON, nullable=True)  # Additional structured data
    ip_address = Column(String(45), nullable=True)  # IPv4 or IPv6
    user_agent = Column(String(500), nullable=True)  # Browser/client info
    result = Column(String(20), nullable=False)  # 'SUCCESS', 'FAILURE', 'PENDING'
    error_message = Column(Text, nullable=True)  # Error details if failed
    category = Column(
        String(50), nullable=True, index=True
    )  # 'Security', 'Packages', 'Hosts', etc.
    entry_type = Column(
        String(50), nullable=True, index=True
    )  # 'Edit', 'Delete', 'Request Update', etc.
    integrity_hash = Column(
        String(64), nullable=True
    )  # SHA-256 hash for tamper-evident logging
    # The hash chain (ROADMAP 28.5, backend/services/audit_chain.py): set when
    # the row is sealed, a few seconds after it is written.
    chain_seq = Column(BigInteger, nullable=True, unique=True, index=True)
    chain_prev = Column(String(64), nullable=True)
    chain_hash = Column(String(64), nullable=True)
    chain_key = Column(String(16), nullable=True)

    def __repr__(self):
        return f"<AuditLog(id={self.id}, user='{self.username}', action='{self.action_type}', entity='{self.entity_type}')>"
