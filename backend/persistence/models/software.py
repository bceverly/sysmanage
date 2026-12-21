# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Software management models for SysManage - packages, updates, and installations.
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import relationship
from sqlalchemy.types import TypeDecorator

from backend.persistence.db import Base
from backend.persistence.models.core import GUID

# Constants for commonly used values
HOST_ID_FK = "host.id"
CASCADE_DELETE_ORPHAN = "all, delete-orphan"
SET_NULL_ACTION = "SET NULL"
USER_ID_FK = "user.id"


class CrossPlatformDateTime(TypeDecorator):  # pylint: disable=too-many-ancestors
    """
    Cross-platform DateTime type that handles timezone differences between PostgreSQL and SQLite.
    """

    impl = DateTime
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(DateTime(timezone=True))
        # For SQLite, use plain DateTime without timezone
        return dialect.type_descriptor(DateTime(timezone=False))

    def process_bind_param(self, value, dialect):
        if value is None:
            return value

        # Ensure we have a datetime object

        if not isinstance(value, datetime):
            return value

        if dialect.name == "sqlite":
            # For SQLite, ensure datetime is naive (no timezone)
            if hasattr(value, "tzinfo") and value.tzinfo is not None:
                # Convert timezone-aware to naive UTC datetime.
                # `timezone` is already imported at module scope; the local
                # `import datetime as dt` was a second import of the same
                # module (CodeQL: "Module is imported more than once").
                utc_dt = value.astimezone(timezone.utc)
                return utc_dt.replace(tzinfo=None)
            return value

        # For PostgreSQL, keep as-is (timezone-aware preferred)
        return value

    def process_result_value(self, value, dialect):
        """Process values retrieved from the database."""
        return value

    def process_literal_param(self, value, dialect):
        """Process literal parameters."""
        return repr(value)

    @property
    def python_type(self):
        """Return the Python type."""

        return datetime


class SoftwarePackage(Base):
    """
    This class holds the object mapping for the software_package table in the
    PostgreSQL database.
    """

    __tablename__ = "software_package"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(
        GUID(), ForeignKey(HOST_ID_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    package_name = Column(String(255), nullable=False, index=True)
    package_version = Column(String(100), nullable=False)
    package_description = Column(Text, nullable=True)
    package_manager = Column(String(50), nullable=False)  # apt, yum, brew, etc.
    architecture = Column(String(50), nullable=True)
    size_bytes = Column(BigInteger, nullable=True)
    vendor = Column(String(255), nullable=True)
    category = Column(String(100), nullable=True)
    license = Column(String(255), nullable=True)
    install_path = Column(String(500), nullable=True)
    install_date = Column(DateTime, nullable=True)
    is_system_package = Column(Boolean, nullable=False, default=False)
    # Snap channel-aware detection (Phase 17.1): tracking channel, revision, and
    # best-effort confinement. Nullable -- only populated for snap packages.
    channel = Column(String(100), nullable=True)
    revision = Column(String(255), nullable=True)  # snap revision or image digest
    # The source package it was built from (Debian, RPM, Alpine): what those
    # distributions' advisories name (q110srcpkg).
    source_package = Column(String(255), nullable=True)
    # That source package's version (Debian's ${source:Version}), which the
    # advisories' fixed versions are in; a binary's own version can differ
    # (libtalloc2 2.4.3+samba4.23.6 is samba 4.23.6) (q120srcver).
    source_version = Column(String(255), nullable=True)
    confinement = Column(String(20), nullable=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    # Relationship back to Host
    host = relationship("Host", back_populates="software_packages")

    def __repr__(self):
        return f"<SoftwarePackage(id={self.id}, package_name='{self.package_name}', version='{self.package_version}', host_id={self.host_id})>"


class PackageUpdate(Base):
    """
    This class holds the object mapping for the package_update table in the
    PostgreSQL database. It tracks available updates for installed packages.
    """

    __tablename__ = "package_update"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(GUID(), ForeignKey(HOST_ID_FK, ondelete="CASCADE"), nullable=False)
    package_name = Column(String(255), nullable=False, index=True)
    bundle_id = Column(
        String(255), nullable=True, index=True
    )  # Actual package ID for package managers
    current_version = Column(String(100), nullable=False)
    available_version = Column(String(100), nullable=False)
    package_manager = Column(String(50), nullable=False)
    update_type = Column(String(20), nullable=False)  # security, bugfix, enhancement
    priority = Column(String(20), nullable=True)  # low, medium, high, critical
    description = Column(Text, nullable=True)
    size_bytes = Column(BigInteger, nullable=True)
    requires_reboot = Column(Boolean, nullable=False, default=False)
    # Held (pinned) by the administrator on the host: apt-mark hold, pkg lock
    # (26.1).  Never applied automatically.
    held = Column(Boolean, nullable=False, default=False, server_default=false())
    status = Column(
        String(20), nullable=False, default="available", index=True
    )  # available, updating, failed
    discovered_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    # Relationship back to Host
    host = relationship("Host", back_populates="package_updates")

    def __repr__(self):
        return f"<PackageUpdate(id={self.id}, package_name='{self.package_name}', current='{self.current_version}', available='{self.available_version}', host_id={self.host_id})>"


class AvailablePackage(Base):
    """
    Packages a specific HOST reports as installable from its configured
    repositories.

    Rows are owned by ``host_id``: a host only ever deletes and rewrites its
    own.  Before that scoping existed the table was one shared catalog per
    (os_name, os_version), which meant every host of an OS transmitted an
    identical ~89k-row catalog and -- worse -- the ingest deleted the whole OS's
    rows before re-inserting, so two same-OS hosts reporting concurrently
    clobbered each other and a host that failed mid-batch truncated the catalog
    for every host of that OS.

    ``os_name``/``os_version`` are retained because the UI answers an OS-level
    question ("what can I install on Ubuntu 26.04?"); those views must therefore
    aggregate DISTINCT across hosts rather than count rows.

    ``host_id`` is a soft reference (no FK): SQLite cannot add one via ALTER, and
    host links elsewhere in this schema are soft for the same reason.  NULL means
    a legacy row written before scoping, owned by no host.
    """

    __tablename__ = "available_packages"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(String(36), nullable=True, index=True)
    package_name = Column(String(255), nullable=False, index=True)
    package_version = Column(String(100), nullable=False)
    package_description = Column(Text, nullable=True)
    package_manager = Column(String(50), nullable=False, index=True)
    os_name = Column(String(100), nullable=False, index=True)
    os_version = Column(String(100), nullable=False, index=True)
    last_updated = Column(DateTime(), nullable=False)
    created_at = Column(DateTime(), nullable=False)

    def __repr__(self):
        return f"<AvailablePackage(id={self.id}, host_id={self.host_id}, package_name='{self.package_name}', version='{self.package_version}', os='{self.os_name} {self.os_version}')>"


class SoftwareInstallationLog(Base):
    """
    This class holds the object mapping for the software_installation_log table in the
    PostgreSQL database. Tracks package installation requests and their execution.
    """

    __tablename__ = "software_installation_log"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(GUID(), ForeignKey(HOST_ID_FK, ondelete="CASCADE"), nullable=False)

    # Installation request details
    package_name = Column(String(255), nullable=False)
    package_manager = Column(String(50), nullable=False)
    requested_version = Column(String(100), nullable=True)
    requested_by = Column(
        String(100), nullable=False
    )  # User who requested installation

    # Request tracking
    installation_id = Column(
        String(36), nullable=False, unique=True, index=True
    )  # UUID for tracking
    status = Column(
        String(20), nullable=False, server_default="pending", index=True
    )  # pending, queued, installing, completed, failed, cancelled

    # Timestamps
    requested_at = Column(DateTime, nullable=False, index=True)
    queued_at = Column(DateTime, nullable=True)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)

    # Installation results
    installed_version = Column(String(100), nullable=True)
    success = Column(Boolean, nullable=True)
    error_message = Column(Text, nullable=True)
    installation_log = Column(Text, nullable=True)  # Command output/logs

    # Metadata
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    # Relationships
    host = relationship("Host", back_populates="software_installation_logs")

    def __repr__(self):
        return (
            f"<SoftwareInstallationLog(id={self.id}, installation_id='{self.installation_id}', "
            f"package_name='{self.package_name}', status='{self.status}', host_id={self.host_id})>"
        )


class InstallationRequest(Base):
    """
    Primary table for tracking package installation requests.
    Each row represents one user request which may include multiple packages.
    """

    __tablename__ = "installation_requests"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(GUID(), ForeignKey(HOST_ID_FK, ondelete="CASCADE"), nullable=False)

    # Request metadata
    requested_by = Column(
        String(100), nullable=False
    )  # User who requested installation
    requested_at = Column(DateTime, nullable=False, index=True)
    completed_at = Column(DateTime, nullable=True)

    # Status tracking
    status = Column(
        String(20), nullable=False, server_default="pending", index=True
    )  # pending, in_progress, completed, failed

    # Operation type - install or uninstall
    operation_type = Column(
        String(20), nullable=False, server_default="install", index=True
    )  # install, uninstall

    # Results
    result_log = Column(Text, nullable=True)  # Captured output from agent

    # Timestamps
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    # Relationships
    host = relationship("Host")
    packages = relationship(
        "InstallationPackage",
        back_populates="installation_request",
        cascade=CASCADE_DELETE_ORPHAN,
    )

    def __repr__(self):
        return (
            f"<InstallationRequest(id='{self.id}', status='{self.status}', "
            f"requested_by='{self.requested_by}', host_id={self.host_id})>"
        )


class InstallationPackage(Base):
    """
    Secondary table for tracking individual packages within an installation request.
    Many-to-one relationship with InstallationRequest.
    """

    __tablename__ = "installation_packages"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    installation_request_id = Column(
        GUID(),
        ForeignKey("installation_requests.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    # Package details
    package_name = Column(String(255), nullable=False)
    package_manager = Column(String(50), nullable=False)

    # Relationships
    installation_request = relationship(
        "InstallationRequest", back_populates="packages"
    )

    def __repr__(self):
        return (
            f"<InstallationPackage(id={self.id}, package_name='{self.package_name}', "
            f"installation_request_id='{self.installation_request_id}')>"
        )


class ThirdPartyRepository(Base):
    """
    This class holds the object mapping for the third_party_repository table.
    Tracks third-party repositories (PPAs, COPRs, OBS, etc.) configured on each host.
    """

    __tablename__ = "third_party_repository"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(
        GUID(), ForeignKey(HOST_ID_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(255), nullable=False)  # Repository name
    type = Column(String(50), nullable=False)  # ppa, copr, obs, zypper, etc.
    url = Column(String(500), nullable=True)  # Repository URL
    enabled = Column(Boolean, nullable=False, default=True)  # Whether repo is enabled
    file_path = Column(String(500), nullable=True)  # Path to repo config file
    last_updated = Column(DateTime, nullable=False)  # When this record was last updated

    # Relationship back to Host
    host = relationship("Host", back_populates="third_party_repositories")

    def __repr__(self):
        return (
            f"<ThirdPartyRepository(id={self.id}, name='{self.name}', "
            f"type='{self.type}', enabled={self.enabled}, host_id={self.host_id})>"
        )


class AntivirusDefault(Base):
    """
    This class holds the object mapping for the antivirus_default table.
    Stores the default antivirus software for each operating system.
    """

    __tablename__ = "antivirus_default"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    os_name = Column(
        String(100), nullable=False, unique=True, index=True
    )  # Ubuntu, Fedora, Windows, etc.
    antivirus_package = Column(
        String(255), nullable=False
    )  # Package name (e.g., clamav, sophos-av)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)

    def __repr__(self):
        return f"<AntivirusDefault(id={self.id}, os_name='{self.os_name}', antivirus_package='{self.antivirus_package}')>"


class AntivirusStatus(Base):
    """
    This class holds the object mapping for the antivirus_status table.
    Stores the current antivirus software status for each host.
    """

    __tablename__ = "antivirus_status"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(
        GUID(), ForeignKey(HOST_ID_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    software_name = Column(String(255), nullable=True)  # Name of antivirus software
    install_path = Column(String(512), nullable=True)  # Installation path
    version = Column(String(100), nullable=True)  # Version number
    enabled = Column(Boolean, nullable=True)  # Whether antivirus is enabled
    last_updated = Column(DateTime, nullable=False)  # UTC datetime, stored as naive

    # Relationship back to Host
    host = relationship("Host", back_populates="antivirus_status")

    def __repr__(self):
        return (
            f"<AntivirusStatus(id={self.id}, host_id={self.host_id}, "
            f"software_name='{self.software_name}', enabled={self.enabled})>"
        )


class CommercialAntivirusStatus(Base):
    """
    This class holds the object mapping for the commercial_antivirus_status table.
    Stores commercial antivirus software status for hosts: one row per
    product (Microsoft Defender, CrowdStrike Falcon, SentinelOne, Sophos,
    Trellix / McAfee, Symantec), ``position`` 0 first.
    """

    __tablename__ = "commercial_antivirus_status"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(
        GUID(), ForeignKey(HOST_ID_FK, ondelete="CASCADE"), nullable=False, index=True
    )

    # Product identification
    product_name = Column(
        String(255), nullable=True
    )  # Name of commercial AV (e.g., "Microsoft Defender")
    product_version = Column(String(100), nullable=True)  # Version of the AV software

    # Core service status flags
    service_enabled = Column(Boolean, nullable=True)  # Core AV service enabled
    antispyware_enabled = Column(
        Boolean, nullable=True
    )  # Antispyware protection enabled
    antivirus_enabled = Column(Boolean, nullable=True)  # Antivirus protection enabled
    realtime_protection_enabled = Column(
        Boolean, nullable=True
    )  # Real-time protection enabled

    # Scan age (in days since last scan)
    # Using BigInteger to handle Windows Defender's 4294967295 (2^32-1) for "never scanned"
    full_scan_age = Column(BigInteger, nullable=True)  # Days since last full scan
    quick_scan_age = Column(BigInteger, nullable=True)  # Days since last quick scan

    # Scan end times (naive UTC datetime)
    full_scan_end_time = Column(
        DateTime, nullable=True
    )  # Last full scan completion time
    quick_scan_end_time = Column(
        DateTime, nullable=True
    )  # Last quick scan completion time

    # Signature/definition information - last updated (naive UTC datetime)
    signature_last_updated = Column(
        DateTime, nullable=True
    )  # When signatures were last updated
    signature_version = Column(String(100), nullable=True)  # Current signature version
    # The scanning engine's own version (Defender's AMEngineVersion; q163avengine)
    engine_version = Column(String(100), nullable=True)

    # Additional status
    tamper_protection_enabled = Column(
        Boolean, nullable=True
    )  # Tamper protection status

    # Several products per host (2026-12-02, migration q132avproducts).
    # vendor: defender, crowdstrike, sentinelone, sophos, trellix, symantec
    # (NULL from an older agent).  position: the agent's order, 0 = the one
    # protecting the host.  on_demand_scan: SysManage's malware scans can run
    # this product's own scanner here (False: status only -- no local scan
    # command, as CrowdStrike and SentinelOne have none).  mode: normal,
    # passive, edr_block, reduced_functionality (NULL: not reported).
    vendor = Column(String(32), nullable=True)
    position = Column(Integer, nullable=False, default=0, server_default="0")
    on_demand_scan = Column(Boolean, nullable=True)
    mode = Column(String(32), nullable=True)

    # Timestamps
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    last_updated = Column(DateTime, nullable=False)  # UTC datetime, stored as naive

    # Relationship back to Host
    host = relationship("Host", back_populates="commercial_antivirus_products")

    def __repr__(self):
        return (
            f"<CommercialAntivirusStatus(id={self.id}, host_id={self.host_id}, "
            f"product_name='{self.product_name}', "
            f"antivirus_enabled={self.antivirus_enabled})>"
        )


class FirewallStatus(Base):
    """
    This class holds the object mapping for the firewall_status table.
    Stores the current firewall status and rules for each host.
    """

    __tablename__ = "firewall_status"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(
        GUID(), ForeignKey(HOST_ID_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    firewall_name = Column(
        String(255), nullable=True
    )  # Name of firewall software (pf, ufw, Windows Firewall, etc.)
    enabled = Column(
        Boolean, nullable=False, default=False
    )  # Whether firewall is enabled
    tcp_open_ports = Column(
        Text, nullable=True
    )  # JSON array of open TCP ports/ranges (legacy)
    udp_open_ports = Column(
        Text, nullable=True
    )  # JSON array of open UDP ports/ranges (legacy)
    ipv4_ports = Column(
        Text, nullable=True
    )  # JSON array of IPv4 ports with protocol tags: [{"port": "22", "protocols": ["tcp"]}]
    ipv6_ports = Column(
        Text, nullable=True
    )  # JSON array of IPv6 ports with protocol tags: [{"port": "22", "protocols": ["tcp"]}]
    last_updated = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )  # UTC datetime, stored as naive

    # Relationship back to Host
    host = relationship("Host", back_populates="firewall_status")

    def __repr__(self):
        return (
            f"<FirewallStatus(id={self.id}, host_id={self.host_id}, "
            f"firewall_name='{self.firewall_name}', enabled={self.enabled})>"
        )


class DefaultRepository(Base):
    """
    This class holds the object mapping for the default_repository table.
    Stores default third-party repositories that should be applied to new hosts
    based on their operating system and package manager.
    """

    __tablename__ = "default_repository"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    os_name = Column(String(100), nullable=False, index=True)
    package_manager = Column(String(50), nullable=False, index=True)
    repository_url = Column(String(1000), nullable=False)
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    created_by = Column(GUID(), nullable=True)  # soft ref to user.id

    def __repr__(self):
        return (
            f"<DefaultRepository(id={self.id}, os_name='{self.os_name}', "
            f"package_manager='{self.package_manager}', repository_url='{self.repository_url}')>"
        )


class EnabledPackageManager(Base):
    """
    This class holds the object mapping for the enabled_package_manager table.
    Stores additional (non-default) package managers that should be enabled on hosts
    based on their operating system. For example, enabling snap or flatpak on Ubuntu
    in addition to the default APT.
    """

    __tablename__ = "enabled_package_manager"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    os_name = Column(String(100), nullable=False, index=True)
    package_manager = Column(String(50), nullable=False, index=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    created_by = Column(GUID(), nullable=True)  # soft ref to user.id

    # Unique constraint on os_name + package_manager
    __table_args__ = (
        UniqueConstraint("os_name", "package_manager", name="uq_enabled_pm_os_pm"),
    )

    def __repr__(self):
        return (
            f"<EnabledPackageManager(id={self.id}, os_name='{self.os_name}', "
            f"package_manager='{self.package_manager}')>"
        )


class FirewallRole(Base):
    """
    This class holds the object mapping for the firewall_role table.
    Stores named firewall roles that define sets of open ports.
    These roles can be assigned to hosts to configure their firewall settings.
    Uses default-deny policy, so only open ports need to be specified.
    """

    __tablename__ = "firewall_role"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    name = Column(String(100), nullable=False, unique=True, index=True)
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    created_by = Column(GUID(), nullable=True)
    updated_at = Column(DateTime, nullable=True)
    updated_by = Column(GUID(), nullable=True)

    # Relationships
    open_ports = relationship(
        "FirewallRoleOpenPort",
        back_populates="firewall_role",
        cascade=CASCADE_DELETE_ORPHAN,
    )
    host_assignments = relationship(
        "HostFirewallRole",
        back_populates="firewall_role",
        cascade=CASCADE_DELETE_ORPHAN,
    )

    def __repr__(self):
        return f"<FirewallRole(id={self.id}, name='{self.name}')>"


class FirewallRoleOpenPort(Base):
    """
    This class holds the object mapping for the firewall_role_open_port table.
    Stores ports that should be open for a firewall role.
    """

    __tablename__ = "firewall_role_open_port"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    firewall_role_id = Column(
        GUID(),
        ForeignKey("firewall_role.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    port_number = Column(Integer, nullable=False, index=True)
    tcp = Column(Boolean, nullable=False, default=True)
    udp = Column(Boolean, nullable=False, default=False)
    ipv4 = Column(Boolean, nullable=False, default=True)
    ipv6 = Column(Boolean, nullable=False, default=True)

    # Relationship
    firewall_role = relationship("FirewallRole", back_populates="open_ports")

    def __repr__(self):
        protocols = []
        if self.tcp:
            protocols.append("TCP")
        if self.udp:
            protocols.append("UDP")
        ip_versions = []
        if self.ipv4:
            ip_versions.append("IPv4")
        if self.ipv6:
            ip_versions.append("IPv6")
        return (
            f"<FirewallRoleOpenPort(id={self.id}, port={self.port_number}, "
            f"protocols={'/'.join(protocols)}, ip={'/'.join(ip_versions)}, "
            f"role_id={self.firewall_role_id})>"
        )


class HostFirewallRole(Base):
    """
    This class holds the object mapping for the host_firewall_role table.
    Maps firewall roles to hosts (many-to-many relationship).
    """

    __tablename__ = "host_firewall_role"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(
        GUID(),
        ForeignKey(HOST_ID_FK, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    firewall_role_id = Column(
        GUID(),
        ForeignKey("firewall_role.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    created_at = Column(
        DateTime,
        nullable=False,
        default=lambda: datetime.now(timezone.utc).replace(tzinfo=None),
    )
    created_by = Column(GUID(), nullable=True)

    # Relationships
    host = relationship("Host", back_populates="firewall_roles")
    firewall_role = relationship("FirewallRole", back_populates="host_assignments")

    def __repr__(self):
        return (
            f"<HostFirewallRole(id={self.id}, host_id={self.host_id}, "
            f"firewall_role_id={self.firewall_role_id})>"
        )
