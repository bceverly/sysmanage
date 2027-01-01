# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Fleet backup with restate (ROADMAP Phase 24, Community scope).

Tenant data, like hosts:

* ``backup_target`` -- where repositories live: the path hosts mount it at,
  the storage host (the NAS's own agent) and the path there.  Community has
  exactly one.  ``seal_mode`` says how the storage side makes each capture
  immutable (``zfs_snapshot``, ``btrfs_snapshot``) or that it does not
  (``none``) -- restate cannot enforce append-only from a host a root
  attacker controls, so the NAS must.  The ``storage_fs_*`` columns are what
  the storage host's agent last reported about the filesystem under
  ``storage_path`` (NULL until it does).
* ``backup_policy`` -- one per host in Community: how often, retention
  (``keep_last``), the check cadence, quiesce.  ``config_version`` bumps on
  every change; the ``*_acked_version`` columns record what the host and the
  storage host last confirmed, so the scheduler re-sends ``backup_configure``
  until both agree.
* ``backup_run`` -- one row per job sent: configure, capture, seal, prune,
  check, du, estimate, restore.  Its id is the ``run_id`` the agent echoes in
  ``backup_result``; ``command_id`` is the queue row that carried it.
* ``backup_snapshot`` -- the snapshots a host's repository holds, refreshed
  from capture, prune and du results; a pruned one keeps its row with
  ``gone_at`` set.
"""

import uuid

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
)
from sqlalchemy.orm import relationship

from backend.persistence.db import Base
from backend.persistence.models.core import GUID

_HOST_FK = "host.id"
_POLICY_FK = "backup_policy.id"


_FK_TARGET = "backup_target.id"


class BackupTarget(Base):
    """Where a tenant's backup repositories live."""

    __tablename__ = "backup_target"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False)
    # The target a new host policy uses unless it names another (q102, 27.3:
    # several targets are Enterprise).  NULL counts as False; with none
    # marked, the oldest target is the default.
    is_default = Column(Boolean, nullable=True)
    # Where the target is -- a site, room or building -- for the operator.
    location = Column(String(255), nullable=True)
    host_mount_point = Column(String(1024), nullable=False)
    # Soft reference (no FK): a NAS host can be removed and re-registered
    # without taking the target's history with it.
    storage_host_id = Column(GUID(), nullable=True, index=True)
    storage_path = Column(String(1024), nullable=True)
    max_concurrent = Column(Integer, nullable=False, default=2)
    # Full-read verifications (restate check --read-all) at once per STORAGE
    # host, counted across every target on it (q139, ROADMAP 28.20).
    max_concurrent_verify = Column(
        Integer, nullable=False, default=1, server_default="1"
    )
    seal_mode = Column(String(16), nullable=False, default="none")
    zfs_dataset = Column(String(255), nullable=True)
    # btrfs seal: read-only snapshots of storage_path (the subvolume) go here.
    btrfs_snapshot_dir = Column(String(1024), nullable=True)
    # The storage host's backup account exports map hosts to (None = restate).
    service_account = Column(String(32), nullable=True)
    # Days the storage host keeps its seal snapshots (q60); NULL = 14.
    seal_keep_days = Column(Integer, nullable=True)
    # How often backup_engine rotates each encrypted policy's key on its own
    # (q66, Pro+ 24.6 S5); NULL = 365 days, 0 = never.
    key_rotation_days = Column(Integer, nullable=True)
    # When the storage path counts as filling up (q60); NULL = 85 / 95.
    space_low_percent = Column(Integer, nullable=True)
    space_critical_percent = Column(Integer, nullable=True)
    # GB of restate write cache per host before it is flagged (q60); NULL = 20.
    cache_budget_gb = Column(Integer, nullable=True)
    storage_fs_type = Column(String(64), nullable=True)
    storage_fs_mount = Column(String(1024), nullable=True)
    storage_fs_checked_at = Column(DateTime, nullable=True)
    storage_is_btrfs_subvolume = Column(Boolean, nullable=True)
    # The snapshot signer (q73, Pro+ backup_engine 24.6): the storage host
    # signs each snapshot between capture and protect with the secret key
    # OpenBAO holds (sign_key_ref, released for one sign job at a time);
    # every backed-up host gets the public key to check restores against.
    sign_public_key = Column(Text, nullable=True)
    sign_fingerprint = Column(String(64), nullable=True)
    sign_key_ref = Column(String(512), nullable=True)
    signing_enabled_at = Column(DateTime, nullable=True)
    # Its post-quantum half (q172, 28.18): restate 5.4 signs each snapshot
    # with both keys once the storage host and its proxy can (ML-DSA-87 +
    # Ed448, the secret in OpenBAO at sign_pq_key_ref); hosts whose restate
    # checks both get the public key as trusted_pq_key.
    sign_pq_public_key = Column(Text, nullable=True)
    sign_pq_fingerprint = Column(String(64), nullable=True)
    sign_pq_key_ref = Column(String(512), nullable=True)
    # The operator's break-glass escrow PUBLIC key (q76): exports default to
    # it.  Only the public half -- never a secret -- so it lives here.
    escrow_public_key = Column(Text, nullable=True)
    escrow_fingerprint = Column(String(64), nullable=True)
    escrow_uid = Column(String(255), nullable=True)
    escrow_saved_at = Column(DateTime, nullable=True)
    escrow_saved_by = Column(String(255), nullable=True)
    # How hosts reach the storage (q84, 25.5): "proxy", restate-proxy on the
    # storage host at proxy_host:proxy_port, trusted
    # through the system store, a site CA (proxy_ca_pem, a certificate, not
    # a secret) or a pinned key (proxy_pin_sha256).  "nfs" is only a target
    # left over from before 28.10, which is sent nothing until switched (the
    # column's server default stays until the column's contract migration).
    transport = Column(String(16), nullable=False, default="proxy")
    proxy_host = Column(String(255), nullable=True)
    proxy_port = Column(Integer, nullable=True)
    proxy_pin_sha256 = Column(String(64), nullable=True)
    proxy_ca_pem = Column(Text, nullable=True)
    # The proxy's certificate, signed by the SysManage CA from the storage
    # host's own request (q85); hosts trust it through that CA.
    proxy_cert_pem = Column(Text, nullable=True)
    # The clients the storage host's grants were last built for (JSON).
    proxy_clients = Column(Text, nullable=True)
    # Bandwidth by the hour, restate-proxy's grant lines (JSON list, q86; Pro+).
    proxy_bandwidth = Column(Text, nullable=True)
    # Off-site copies (q105, 27.3, Enterprise): the target each of this
    # target's repositories is copied to -- a restate-proxy target on
    # another storage host, which the copies can be added to but never
    # deleted from.
    replica_target_id = Column(GUID(), nullable=True)
    # Multi-tenancy (q129, 27.4): the operator's backup storage pool this
    # target is the tenant's directory on -- a soft reference to
    # registry_backup_pool (another partition).  Its paths are the
    # operator's; NULL = the tenant's own storage.
    pool_id = Column(GUID(), nullable=True)
    created_at = Column(DateTime, nullable=False)
    created_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, nullable=False)


class BackupPolicy(Base):
    """One host's backup schedule and retention."""

    __tablename__ = "backup_policy"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(
        GUID(),
        ForeignKey(_HOST_FK, ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    target_id = Column(
        GUID(), ForeignKey(_FK_TARGET, ondelete="CASCADE"), nullable=False
    )
    enabled = Column(Boolean, nullable=False, default=True)
    interval_hours = Column(Integer, nullable=False, default=24)
    window_start_hour = Column(Integer, nullable=True)  # UTC, 0-23
    keep_last = Column(Integer, nullable=False, default=30)
    # Grandfather-father-son (q67, Pro+ to set, always honored): the newest
    # snapshot of each of the last N days / ISO weeks / months; NULL = unused.
    keep_daily = Column(Integer, nullable=True)
    keep_weekly = Column(Integer, nullable=True)
    keep_monthly = Column(Integer, nullable=True)
    # ... and of the last N years (q68; restate 2.2.0.12 on the storage host).
    keep_yearly = Column(Integer, nullable=True)
    check_interval_days = Column(Integer, nullable=False, default=7)
    # Pro+ scheduled verification (q69): a full-read check on the host every
    # N days; NULL / 0 = off.
    verify_interval_days = Column(Integer, nullable=True)
    quiesce = Column(Boolean, nullable=False, default=False)
    quiesce_with = Column(Text, nullable=True)  # JSON list of hook names
    # JSON lists of restate path patterns: kept although the built-in rules
    # leave them out / left out.  The agent writes them as a rules file.
    keep_paths = Column(Text, nullable=True)
    skip_paths = Column(Text, nullable=True)
    # A bulk "Back up now" waiting for a free slot under the target's cap.
    capture_requested_at = Column(DateTime, nullable=True)
    # The storage host's latest audit of this host's repository (JSON list of
    # {code, level, params}): service account, restate-proxy, append-only.
    storage_audit = Column(Text, nullable=True)
    storage_audit_at = Column(DateTime, nullable=True)
    # The storage host's restate has ``protect`` (2.1.0.1+) and its job is
    # installed (q59): capture -> protect -> seal -> prune.
    storage_protects = Column(Boolean, nullable=False, default=False)
    # Quiesce hooks the host's restate reports present (JSON list, q59).
    available_hooks = Column(Text, nullable=True)
    # What the host's restate offers: list / status / cache (JSON, q60).
    host_abilities = Column(Text, nullable=True)
    # The host's network shares its backup leaves out, as its agent last
    # reported: JSON {"excluded", "kept", "native"} (q71).
    network_mounts = Column(Text, nullable=True)
    # What the storage host's restate offers that the server must know
    # before allowing it: keep_yearly (JSON list, q68).
    storage_abilities = Column(Text, nullable=True)
    estimate_bytes = Column(BigInteger, nullable=True)
    # The estimate's largest directories, JSON [{path, bytes}] (24.8).
    estimate_dirs = Column(Text, nullable=True)
    # Encryption (Pro+ backup_engine, 24.6).  The repository directory under
    # the target, when it is not the default ``<fqdn>-<short id>`` -- an
    # encrypted repository is a NEW one (restate cannot convert in place);
    # the one before it stays read-only and restorable.  Only the public key
    # and fingerprint are here; the secret key is in OpenBAO
    # (``encrypt_key_ref``).  Community never sets any of them.
    repository_dir = Column(String(255), nullable=True)
    previous_repository_dir = Column(String(255), nullable=True)
    encrypt_public_key = Column(Text, nullable=True)
    encrypt_fingerprint = Column(String(64), nullable=True)
    encrypt_key_ref = Column(String(1024), nullable=True)
    encrypted_at = Column(DateTime, nullable=True)
    # When the current key was made by a rotation (q66); every key the policy
    # has held is a BackupPolicyKey row.
    encrypt_rotated_at = Column(DateTime, nullable=True)
    # Rekey (q172, 28.18, restate 5.5): an operator asked for the repository
    # to be moved onto its post-quantum key (the grant then allows it), the
    # repository then read back with that key alone, and the proxy's undo
    # journal (the old RSA-wrapped session keys) removed.
    rekey_requested_at = Column(DateTime, nullable=True)
    rekey_checked_at = Column(DateTime, nullable=True)
    rekey_undo_dropped_at = Column(DateTime, nullable=True)
    # When an administrator asked for a new full of the repository's dataset
    # in the off-site cloud copy after the rekey (q180, backup_rekey_offsite).
    rekey_offsite_full_at = Column(DateTime, nullable=True)
    repository_bytes = Column(BigInteger, nullable=True)
    # When the backup managers were told this host has not been seen for
    # longer than the gone-host threshold with backups still on storage
    # (28.24); cleared once it is seen again.
    silent_notified_at = Column(DateTime, nullable=True)
    # Paths the drift timeline hides as expected churn on this host, restate
    # patterns as a JSON list (q74, Pro+ 24.7); logs and caches are hidden by
    # default besides.
    drift_ignore = Column(Text, nullable=True)
    # The tag policy this host's settings come from (q75, Pro+ 24.6); NULL =
    # the host's own policy, which always beats any tag policy.
    tag_policy_id = Column(GUID(), nullable=True)
    # This host is the SysManage server and this is its own backup (q82,
    # 25.9): the databases are always paused for the capture, and OpenBAO's
    # init material and token are always left out (services/backup_server_paths).
    server_preset = Column(Boolean, nullable=False, default=False)
    # The CURRENT repository is encrypted to the tenant's own public key
    # (q179, 28.5, MULTITENANT_SAAS): its secret half never touches the
    # server, so SysManage cannot read it (services/backup_tenant_key).
    tenant_keyed = Column(Boolean, nullable=False, default=False)
    # When an administrator moved the repository onto the tenant's key in
    # place, through the rekey (q184, 28.5): the read-back then runs on the
    # tenant's key host (services/backup_tenant_switch).
    tenant_switch_at = Column(DateTime, nullable=True)
    # Restore readiness (27.1, Enterprise backup_ops_engine): the recovery
    # point objective -- the oldest the last good backup may be -- in hours;
    # NULL = twice the interval (one missed backup is a breach).
    rpo_hours = Column(Integer, nullable=True)
    # The SHA-256 of the proxy tokens this policy's host made for itself
    # (q84, 25.5): the host keeps the tokens, the storage host's grants name
    # these.  _old while a rotation is under way; previous for the repository
    # before Pro+ encryption.
    proxy_token_sha256 = Column(String(64), nullable=True)
    proxy_token_sha256_old = Column(String(64), nullable=True)
    # The token the host will rotate to, granted before it is used (q87).
    proxy_token_sha256_next = Column(String(64), nullable=True)
    proxy_previous_token_sha256 = Column(String(64), nullable=True)
    config_version = Column(Integer, nullable=False, default=1)
    host_acked_version = Column(Integer, nullable=False, default=0)
    storage_acked_version = Column(Integer, nullable=False, default=0)
    restate_version = Column(String(64), nullable=True)
    storage_restate_version = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False)
    created_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, nullable=False)


class BackupTagPolicy(Base):
    """A backup policy for every host carrying a tag (Pro+ 24.6, q75): its
    settings are applied to each such host's own ``backup_policy`` row.  The
    lowest ``priority`` wins where several cover a host; a host's own policy
    beats them all."""

    __tablename__ = "backup_tag_policy"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False, unique=True)
    tag_id = Column(
        GUID(), ForeignKey("tags.id", ondelete="CASCADE"), nullable=False, index=True
    )
    priority = Column(Integer, nullable=False, default=100)
    enabled = Column(Boolean, nullable=False, default=True)
    # JSON: the per-host policy fields (backups.PolicyBody).
    settings = Column(Text, nullable=False)
    # The target its hosts back up to (q102, Enterprise); NULL = the default.
    # Soft reference: a target a tag policy names cannot be deleted.
    target_id = Column(GUID(), nullable=True)
    # "federation" when the federation controller pushed it to this site
    # (q103, 27.3): it is changed there, never here.  NULL = this site's own.
    managed_by = Column(String(32), nullable=True)
    created_at = Column(DateTime, nullable=False)
    created_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, nullable=False)


class BackupRun(Base):
    """One backup job sent to a host or to the storage host."""

    __tablename__ = "backup_run"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    policy_id = Column(
        GUID(),
        ForeignKey(_POLICY_FK, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Where it runs: the backed-up host, or the storage host.
    host_id = Column(
        GUID(), ForeignKey(_HOST_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    action = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False, default="queued", index=True)
    exit_code = Column(Integer, nullable=True)
    queued_at = Column(DateTime, nullable=False)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    # When the agent fetched this run's decryption keys (Pro+, 24.6 S4): a
    # run's keys are released once, and never stored anywhere on the server.
    key_released_at = Column(DateTime, nullable=True)
    result = Column(Text, nullable=True)  # restate's result JSON, as sent
    snapshot = Column(String(255), nullable=True)
    progress = Column(Text, nullable=True)  # the latest progress line (JSON)
    message = Column(String(1000), nullable=True)
    restate_version = Column(String(64), nullable=True)
    requested_by = Column(String(255), nullable=True)
    command_id = Column(String(64), nullable=True, index=True)
    parameters = Column(Text, nullable=True)  # JSON: what was asked
    # "Clear" on the job list hides a finished run; it is not deleted (the
    # scheduler and the status read history; the audit log keeps it).
    dismissed_at = Column(DateTime, nullable=True)


class BackupSnapshot(Base):
    """A snapshot in one host's repository."""

    __tablename__ = "backup_snapshot"
    __table_args__ = (
        UniqueConstraint("policy_id", "name", name="uq_backup_snapshot_name"),
    )

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    policy_id = Column(
        GUID(),
        ForeignKey(_POLICY_FK, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    host_id = Column(
        GUID(), ForeignKey(_HOST_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(255), nullable=False)
    # Which of the policy's repositories holds it (NULL = the default one);
    # after encryption starts a new repository the old snapshots stay.
    repository_dir = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=True)
    bytes = Column(BigInteger, nullable=True)
    new_bytes = Column(BigInteger, nullable=True)
    unique_bytes = Column(BigInteger, nullable=True)
    files = Column(BigInteger, nullable=True)
    signed = Column(Boolean, nullable=False, default=False)
    # The key restate signed it with (q73): the target's signer, by fingerprint.
    signer = Column(String(64), nullable=True)
    seen_at = Column(DateTime, nullable=False)
    gone_at = Column(DateTime, nullable=True)


class BackupSnapshotDiff(Base):
    """What changed between two snapshots of a host's repository (q74, Pro+
    drift timeline, 24.7): restate ``diff --packages`` run on the host after
    each capture, from the snapshot before it.  The counts are the whole
    diff's; ``changes`` and ``packages`` (JSON) hold its first 1000 of each,
    as restate's result does, flagged by the ``*_truncated`` columns.
    ``status`` is ok, or failed with ``message``; a pair is compared once."""

    __tablename__ = "backup_snapshot_diff"
    __table_args__ = (
        UniqueConstraint(
            "policy_id", "from_snapshot", "to_snapshot", name="uq_backup_snapshot_diff"
        ),
    )

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    policy_id = Column(
        GUID(),
        ForeignKey(_POLICY_FK, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    host_id = Column(
        GUID(), ForeignKey(_HOST_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    from_snapshot = Column(String(255), nullable=False)
    to_snapshot = Column(String(255), nullable=False)
    run_id = Column(GUID(), nullable=True)
    status = Column(String(16), nullable=False)
    message = Column(Text, nullable=True)
    added = Column(Integer, nullable=True)
    deleted = Column(Integer, nullable=True)
    modified = Column(Integer, nullable=True)
    packages_changed = Column(Integer, nullable=True)
    explained = Column(Integer, nullable=True)
    changes = Column(Text, nullable=True)
    packages = Column(Text, nullable=True)
    truncated = Column(Boolean, nullable=False, default=False)
    packages_truncated = Column(Boolean, nullable=False, default=False)
    computed_at = Column(DateTime, nullable=False)


class BackupPolicyKey(Base):
    """One encryption key a policy has held (q66, Pro+ backup_engine 24.6
    S5).  Rotation makes a new, independent key pair; new captures use only
    the newest, and a restore is given every key not yet retired, since a
    capture after a rotation reuses packs written before it.  Only the
    fingerprint and the OpenBAO reference of the secret key are here."""

    __tablename__ = "backup_policy_key"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    policy_id = Column(
        GUID(),
        ForeignKey(_POLICY_FK, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    fingerprint = Column(String(64), nullable=False)
    # The encryption subkey's 16-hex key id, as restate's keyless ``du``
    # report names the key a file is sealed to.
    subkey_id = Column(String(16), nullable=True)
    # The OpenBAO reference of the secret key; none for the server's own
    # policy, encrypted to the operator's escrow key (q83, 25.9).
    key_ref = Column(String(1024), nullable=True)
    created_at = Column(DateTime, nullable=False)
    replaced_at = Column(DateTime, nullable=True)
    retired_at = Column(DateTime, nullable=True)


class BackupEquip(Base):
    """The last "Equip for backup" of a host: its agent installing restate
    (Ubuntu's PPA, FreeBSD's release package).  ``status`` is running, ok or
    failed; ``reason`` the agent's code on failure (unsupported, no_release,
    download_failed, checksum_mismatch, install_failed), ``detail`` the tail
    of the tool's output."""

    __tablename__ = "backup_equip"

    host_id = Column(GUID(), ForeignKey(_HOST_FK, ondelete="CASCADE"), primary_key=True)
    status = Column(String(16), nullable=False)
    reason = Column(String(32), nullable=True)
    detail = Column(Text, nullable=True)
    installed = Column(String(32), nullable=True)
    command_id = Column(String(36), nullable=True, index=True)
    requested_by = Column(String(255), nullable=True)
    requested_at = Column(DateTime, nullable=False)
    finished_at = Column(DateTime, nullable=True)
    # Windows (q131): Microsoft Defender's process exclusion for restate --
    # added, present, blocked, failed or no_defender; NULL elsewhere.
    defender_exclusion = Column(String(16), nullable=True)
    # The other antivirus products, JSON list of {"product", "status"}
    # (manual: the vendor's console; not_supported).
    antivirus_exclusions = Column(Text, nullable=True)


class BackupReach(Base):
    """Can this host reach the backup storage?  The agent's last check of the
    target's restate-proxy (its address and port, and a TLS handshake).
    ``reachable`` is None while a check is out; a check of another address
    (the storage host moved) is not this one's answer."""

    __tablename__ = "backup_reach"

    host_id = Column(GUID(), ForeignKey(_HOST_FK, ondelete="CASCADE"), primary_key=True)
    address = Column(String(255), nullable=False)
    port = Column(Integer, nullable=False)
    reachable = Column(Boolean, nullable=True)
    error = Column(String(255), nullable=True)
    command_id = Column(String(36), nullable=True, index=True)
    requested_at = Column(DateTime, nullable=False)
    checked_at = Column(DateTime, nullable=True)


class BackupRestoreRequest(Base):
    """A restore waiting for a second approver (four-eyes, 27.2, Enterprise
    ``backup_ops_engine``): asked for by one person with the restore role,
    sent only when another approves it.  ``body`` is the restore exactly as
    asked (the API's RestoreBody, JSON), so what is approved is what runs."""

    __tablename__ = "backup_restore_request"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    # None for a fleet-wide command (28.5, q151fleet4eyes): its hosts are in
    # ``body``.
    host_id = Column(
        GUID(), ForeignKey(_HOST_FK, ondelete="CASCADE"), nullable=True, index=True
    )
    # restore / rebuild / clone / wipe / migrate (q112requestkind), and the
    # fleet-wide commands (backend/services/fleet_four_eyes.py)
    kind = Column(String(16), nullable=False, default="restore")
    body = Column(Text, nullable=False)
    target = Column(Text, nullable=True)  # JSON: where a rebuild or clone goes
    # pending / approved / rejected / withdrawn / expired
    status = Column(String(16), nullable=False, default="pending", index=True)
    requested_by = Column(String(255), nullable=False)
    requested_at = Column(DateTime, nullable=False)
    decided_by = Column(String(255), nullable=True)
    decided_at = Column(DateTime, nullable=True)
    reason = Column(String(500), nullable=True)  # why rejected
    run_id = Column(GUID(), nullable=True)  # the restore, once approved


class BackupFleetRestore(Base):
    """One restore asked of many hosts, released in waves (27.2, Enterprise
    ``backup_ops_engine``).  Each host restores its own newest snapshot, or
    its newest taken before ``before_at``; ``include`` / ``exclude`` are JSON
    lists of paths, as a single restore's."""

    __tablename__ = "backup_fleet_restore"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False)
    include = Column(Text, nullable=False)
    exclude = Column(Text, nullable=True)
    before_at = Column(DateTime, nullable=True)
    in_place = Column(Boolean, nullable=False, default=False)
    dry_run = Column(Boolean, nullable=False, default=False)
    allow_unsigned = Column(Boolean, nullable=False, default=False)
    concurrency = Column(Integer, nullable=False, default=5)
    # awaiting_approval / running / completed / canceled / rejected
    status = Column(String(24), nullable=False, index=True)
    created_by = Column(String(255), nullable=False)
    created_at = Column(DateTime, nullable=False)
    approved_by = Column(String(255), nullable=True)
    finished_at = Column(DateTime, nullable=True)
    # None / "restore": the paths restored on each host; "rebuild": each host
    # rebuilt over PXE onto its own machine (q126recovery).
    mode = Column(String(16), nullable=True)
    install_source_id = Column(GUID(), nullable=True)
    targets = relationship(
        "BackupFleetRestoreTarget",
        back_populates="job",
        cascade="all, delete-orphan",
        # The order the hosts were listed in; rows from before q116 have no
        # position and go last, by id.
        order_by=lambda: [
            BackupFleetRestoreTarget.position.is_(None),
            BackupFleetRestoreTarget.position,
            BackupFleetRestoreTarget.id,
        ],
    )


class BackupFleetRestoreTarget(Base):
    """One host of a fleet restore: waiting / running / ok / failed / skipped
    / canceled, the snapshot it restores and the run that did it."""

    __tablename__ = "backup_fleet_restore_target"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    job_id = Column(
        GUID(),
        ForeignKey("backup_fleet_restore.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    host_id = Column(
        GUID(), ForeignKey(_HOST_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    status = Column(String(16), nullable=False, default="waiting", index=True)
    # Where the host was in the job's list: released in that order.
    position = Column(Integer, nullable=True)
    snapshot = Column(String(255), nullable=True)
    run_id = Column(GUID(), nullable=True)
    recovery_id = Column(GUID(), nullable=True)  # a rebuild's (q126recovery)
    message = Column(String(500), nullable=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    # Orders the inserts after the job's (a raw ForeignKey does not).
    job = relationship("BackupFleetRestore", back_populates="targets")


class BackupLegalHold(Base):
    """A snapshot under legal hold (27.2, Enterprise ``backup_ops_engine`` to
    place or release): every prune of its repository keeps it until it is
    released (restate 3.4.0.0 ``keep_snapshot``).  Honored whatever the
    license -- a lapse must never delete held data -- with its owner and
    reason, and who placed and released it, audited."""

    __tablename__ = "backup_legal_hold"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    policy_id = Column(
        GUID(), ForeignKey(_POLICY_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    host_id = Column(
        GUID(), ForeignKey(_HOST_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    snapshot = Column(String(255), nullable=False)
    # Whose hold it is (a matter, a case, a person) and why.
    owner = Column(String(255), nullable=False)
    reason = Column(String(1000), nullable=False)
    placed_by = Column(String(255), nullable=False)
    placed_at = Column(DateTime, nullable=False)
    released_by = Column(String(255), nullable=True)
    released_at = Column(DateTime, nullable=True)


class BackupReplica(Base):
    """One host's off-site copy (27.3, q105): its repository on the target
    its own target copies to.  The source storage host copies each snapshot
    in through restate-proxy with a token of its own (an append-only grant,
    so the source site can never delete the copy); the off-site storage
    host prepares, protects, seals, prunes (the source policy's retention
    and legal holds) and sizes it, configured as a repository of its own
    under this row's id."""

    __tablename__ = "backup_replica"
    __table_args__ = (
        UniqueConstraint(
            "policy_id", "target_id", name="uq_backup_replica_policy_target"
        ),
    )

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    policy_id = Column(
        GUID(), ForeignKey(_POLICY_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    target_id = Column(
        GUID(),
        ForeignKey(_FK_TARGET, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    repo_dir = Column(String(255), nullable=False)
    # The off-site storage host's job files: bumped on change, acknowledged
    # by its configure, as a policy's storage side is.
    config_version = Column(Integer, nullable=False, default=1)
    acked_version = Column(Integer, nullable=True)
    prepared_at = Column(DateTime, nullable=True)
    # The source storage host's copy token (its SHA-256 only), and the one
    # before it while a configure carrying the new one is on its way.
    token_sha256 = Column(String(64), nullable=True)
    token_sha256_old = Column(String(64), nullable=True)
    # The backed-up host's own read token for the copy (q106): a restore
    # reads it through the proxy while the host's own site is down.
    read_token_sha256 = Column(String(64), nullable=True)
    read_token_sha256_old = Column(String(64), nullable=True)
    # What the off-site du last listed (JSON names), and what the off-site
    # prune dropped (JSON names, the latest few hundred) -- never copied
    # again, or the two prunes would fight.
    snapshots = Column(Text, nullable=True)
    pruned = Column(Text, nullable=True)
    newest_snapshot = Column(String(255), nullable=True)
    newest_at = Column(DateTime, nullable=True)
    repository_bytes = Column(BigInteger, nullable=True)
    last_copy_at = Column(DateTime, nullable=True)
    last_copy_status = Column(String(32), nullable=True)
    last_copy_error = Column(String(1000), nullable=True)
    # What the off-site storage host's restate offers (JSON, its configure
    # reply): a prune naming held snapshots goes only where it keeps them.
    abilities = Column(Text, nullable=True)
    # Bringing the copy onto the post-quantum key after its source's rekey
    # (q181, restate 6.0.0.10 ``copy_rewrap``): when asked, the snapshots
    # copied again since (JSON names), how many files the off-site proxy
    # staged for its storage host's root to put in place, and when the copy
    # was confirmed post-quantum (du) and whole (keyless check).
    rewrap_requested_at = Column(DateTime, nullable=True)
    rewrap_done = Column(Text, nullable=True)
    rewrap_staged = Column(Integer, nullable=True)
    rewrap_checked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)


class BackupMove(Base):
    """A host moving to another target with its backups (27.3, q107): copy,
    then switch.  Its repository is copied into the new target the way an
    off-site copy is -- the source storage host copies each snapshot in
    through the new target's restate-proxy with a token of its own, and the
    new storage host keeps the copy under this row's id, in the directory the
    host's own repository will have there -- then checked, and only then does
    the policy name the new target.  The old repository is kept as it is
    until ``keep_until`` (NULL: for good)."""

    __tablename__ = "backup_move"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    policy_id = Column(
        GUID(), ForeignKey(_POLICY_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    # The target it moves to (named as an off-site copy's holder is).
    target_id = Column(
        GUID(),
        ForeignKey(_FK_TARGET, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    from_target_id = Column(
        GUID(), ForeignKey(_FK_TARGET, ondelete="SET NULL"), nullable=True
    )
    repo_dir = Column(String(255), nullable=False)
    # copying -> verifying -> switched; or failed, canceled.
    status = Column(String(16), nullable=False)
    error = Column(String(1000), nullable=True)
    config_version = Column(Integer, nullable=False, default=1)
    acked_version = Column(Integer, nullable=True)
    prepared_at = Column(DateTime, nullable=True)
    token_sha256 = Column(String(64), nullable=True)
    token_sha256_old = Column(String(64), nullable=True)
    # What the new storage host's du last listed (JSON names); ``pruned`` is
    # always empty (nothing is pruned there before the switch).
    snapshots = Column(Text, nullable=True)
    pruned = Column(Text, nullable=True)
    repository_bytes = Column(BigInteger, nullable=True)
    last_copy_at = Column(DateTime, nullable=True)
    last_copy_status = Column(String(32), nullable=True)
    last_copy_error = Column(String(1000), nullable=True)
    abilities = Column(Text, nullable=True)
    verified_at = Column(DateTime, nullable=True)
    switched_at = Column(DateTime, nullable=True)
    keep_until = Column(DateTime, nullable=True)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)
