# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
API-test ORM schema mirror, part C: automatic updates (ROADMAP 26.1-26.4) and
recovery at scale (27.2), the automation engine's records (28.5) and passkeys (28.33).

SQLite-compatible, hand-written mirrors of the production models.  See
``tests/api/conftest.py`` for the full rationale and the maintenance warning.
"""

import uuid

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Integer,
    String,
    Text,
)

from backend.persistence.models.core import GUID
from tests.api._orm_mirror_base import TestBase


class UpgradeProfileHost(TestBase):
    __tablename__ = "upgrade_profile_host"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    profile_id = Column(GUID(), nullable=False)
    host_id = Column(GUID(), nullable=False)


class AutoUpdateSettings(TestBase):
    __tablename__ = "auto_update_settings"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    hold_all = Column(Boolean, nullable=False, default=False, server_default="0")
    hold_reason = Column(String(1000), nullable=True)
    hold_by = Column(String(255), nullable=True)
    hold_at = Column(DateTime, nullable=True)
    retry_after_hours = Column(Integer, nullable=False, default=24)
    reboot_timeout_minutes = Column(Integer, nullable=False, default=30)
    critical_threshold = Column(
        String(8), nullable=False, default="critical", server_default="critical"
    )
    # 27.8 (q119kernelhygiene)
    cleanup_mode = Column(
        String(8), nullable=False, default="apply", server_default="apply"
    )
    updated_at = Column(DateTime, nullable=True)


class AutoUpdateRun(TestBase):
    __tablename__ = "auto_update_run"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    profile_id = Column(GUID(), nullable=True)
    profile_name = Column(String(120), nullable=False)
    host_id = Column(GUID(), nullable=False)
    status = Column(String(16), nullable=False)
    reason = Column(String(40), nullable=True)
    triggered_by = Column(String(255), nullable=True)
    packages = Column(JSON, nullable=True)
    skipped = Column(JSON, nullable=True)
    applied_count = Column(Integer, nullable=False, default=0)
    failed_count = Column(Integer, nullable=False, default=0)
    failures = Column(JSON, nullable=True)
    reboot_needed = Column(Boolean, nullable=False, default=False, server_default="0")
    reboot_status = Column(String(12), nullable=False, default="none")
    reboot_queued_at = Column(DateTime, nullable=True)
    reboot_back_at = Column(DateTime, nullable=True)
    command_id = Column(String(36), nullable=True)
    queued_at = Column(DateTime, nullable=False)
    release_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    acknowledged_by = Column(String(255), nullable=True)
    acknowledged_at = Column(DateTime, nullable=True)
    rollout_id = Column(GUID(), nullable=True)
    rollout_stage = Column(Integer, nullable=True)


class UpgradeProfileRolloutStage(TestBase):
    __tablename__ = "upgrade_profile_rollout_stage"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    profile_id = Column(GUID(), nullable=False)
    position = Column(Integer, nullable=False)
    name = Column(String(120), nullable=False)
    tag_id = Column(GUID(), nullable=True)
    soak_minutes = Column(Integer, nullable=False, default=0, server_default="0")


class AutoUpdateRollout(TestBase):
    __tablename__ = "auto_update_rollout"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    profile_id = Column(GUID(), nullable=True)
    profile_name = Column(String(120), nullable=False)
    status = Column(String(16), nullable=False)
    stage_index = Column(Integer, nullable=False, default=0, server_default="0")
    stages = Column(JSON, nullable=True)
    triggered_by = Column(String(255), nullable=True)
    started_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    halt_reason = Column(String(40), nullable=True)
    halt_detail = Column(JSON, nullable=True)
    halted_at = Column(DateTime, nullable=True)
    ended_by = Column(String(255), nullable=True)
    end_reason = Column(String(1000), nullable=True)


class UbuntuProInfo(TestBase):
    """Read by a host's page for the Livepatch state beside its reboot flag
    (backend/services/reboot_context, 2026-12-01)."""

    __tablename__ = "ubuntu_pro_info"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(GUID(), nullable=False, unique=True)
    attached = Column(Boolean, nullable=False, default=False)
    subscription_name = Column(String(255), nullable=True)
    account_name = Column(String(255), nullable=True)
    contract_name = Column(String(255), nullable=True)
    tech_support_level = Column(String(100), nullable=True)
    expires = Column(DateTime, nullable=True)
    livepatch_enabled = Column(Boolean, nullable=False, default=False)
    livepatch_client_version = Column(String(50), nullable=True)
    livepatch_patch_state = Column(String(50), nullable=True)
    livepatch_check_state = Column(String(50), nullable=True)
    livepatch_patch_version = Column(String(50), nullable=True)
    livepatch_kernel = Column(String(255), nullable=True)
    livepatch_last_check = Column(DateTime, nullable=True)
    livepatch_fixes = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=True)


# --- recovery at scale (27.2, q126recovery) ----------------------------------


class BackupRecovery(TestBase):
    __tablename__ = "backup_recovery"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    kind = Column(String(16), nullable=False)
    state = Column(String(24), nullable=False)
    source_host_id = Column(GUID(), nullable=False)
    policy_id = Column(GUID(), nullable=True)
    target_host_id = Column(GUID(), nullable=True)
    new_host_id = Column(GUID(), nullable=True)
    child_id = Column(GUID(), nullable=True)
    assignment_id = Column(GUID(), nullable=True)
    snapshot = Column(String(128), nullable=True)
    name = Column(String(255), nullable=True)
    options = Column(Text, nullable=True)
    result = Column(Text, nullable=True)
    source_action = Column(String(16), nullable=False, default="leave")
    source_state = Column(String(24), nullable=True)
    run_id = Column(GUID(), nullable=True)
    message = Column(String(500), nullable=True)
    fleet_job_id = Column(GUID(), nullable=True)
    requested_by = Column(String(255), nullable=False)
    approved_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)
    finished_at = Column(DateTime, nullable=True)


class BackupDrillPolicy(TestBase):
    __tablename__ = "backup_drill_policy"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(GUID(), nullable=False, unique=True)
    enabled = Column(Boolean, nullable=False, default=True)
    interval_days = Column(Integer, nullable=False, default=30)
    hypervisor_host_id = Column(GUID(), nullable=True)
    network = Column(String(80), nullable=True)
    probes = Column(Text, nullable=True)
    last_started_at = Column(DateTime, nullable=True)
    created_by = Column(String(255), nullable=False)
    updated_at = Column(DateTime, nullable=False)


# --- package and kernel hygiene, fleet cleanup policies (27.8, q119 + q127) --


class PackageCleanupRun(TestBase):
    __tablename__ = "package_cleanup_run"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(GUID(), nullable=False)
    mode = Column(String(8), nullable=False)
    status = Column(String(20), nullable=False)
    trigger = Column(String(16), nullable=False, default="manual")
    requested_by = Column(String(255), nullable=True)
    protected = Column(JSON, nullable=True)
    approved = Column(JSON, nullable=True)
    packages = Column(JSON, nullable=True)
    kept = Column(JSON, nullable=True)
    running_kernel = Column(String(128), nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False)
    completed_at = Column(DateTime, nullable=True)
    rollout_id = Column(GUID(), nullable=True)
    rollout_stage = Column(Integer, nullable=True)
    reclaimable_bytes = Column(BigInteger, nullable=True)
    cache_bytes = Column(BigInteger, nullable=True)
    cache_status = Column(String(24), nullable=True)


class PackageCleanupPolicy(TestBase):
    __tablename__ = "package_cleanup_policy"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    name = Column(String(120), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    tag_id = Column(GUID(), nullable=True)
    cron = Column(String(100), nullable=False)
    mode = Column(String(8), nullable=False, default="apply")
    keep_kernels = Column(Integer, nullable=False, default=2)
    remove_orphans = Column(Boolean, nullable=False, default=True)
    clean_caches = Column(Boolean, nullable=False, default=False)
    never_remove = Column(JSON, nullable=True)
    stages = Column(JSON, nullable=True)
    max_failure_pct = Column(Integer, nullable=False, default=0)
    next_run = Column(DateTime, nullable=True)
    last_run = Column(DateTime, nullable=True)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=True)


class PackageCleanupRollout(TestBase):
    __tablename__ = "package_cleanup_rollout"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    policy_id = Column(GUID(), nullable=True)
    policy_name = Column(String(120), nullable=False)
    mode = Column(String(8), nullable=False)
    options = Column(JSON, nullable=True)
    status = Column(String(16), nullable=False)
    stage_index = Column(Integer, nullable=False, default=0)
    stages = Column(JSON, nullable=True)
    triggered_by = Column(String(255), nullable=True)
    started_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    halt_reason = Column(String(40), nullable=True)
    halt_detail = Column(JSON, nullable=True)
    halted_at = Column(DateTime, nullable=True)
    ended_by = Column(String(255), nullable=True)
    end_reason = Column(String(1000), nullable=True)


class HostVolumeOwner(TestBase):
    """A Mac's volume owner account; the password is in OpenBAO (2026-12-20)."""

    __tablename__ = "host_volume_owner"
    host_id = Column(GUID(), primary_key=True)
    username = Column(String(255), nullable=False)
    vault_path = Column(String(500), nullable=False)
    set_at = Column(DateTime, nullable=False)
    set_by = Column(String(255), nullable=True)
    last_sent_at = Column(DateTime, nullable=True)


# The automation engine's scripts, runs and schedules (28.5, 2026-12-21).


class AutomationScript(TestBase):
    __tablename__ = "automation_script"
    id = Column(String(36), primary_key=True)
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    shell = Column(String(32), nullable=False)
    content = Column(Text, nullable=False)
    parameters = Column(JSON, nullable=False, default=list)
    timeout_seconds = Column(Integer, nullable=False, default=300)
    requires_approval = Column(Boolean, nullable=False, default=False)
    tags = Column(JSON, nullable=False, default=list)
    version = Column(Integer, nullable=False, default=1)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=True)
    secret_ref = Column(String(512), nullable=True)


class AutomationScriptVersion(TestBase):
    __tablename__ = "automation_script_version"
    script_id = Column(String(36), primary_key=True)
    version = Column(Integer, primary_key=True)
    content = Column(Text, nullable=False)
    parameters = Column(JSON, nullable=False, default=list)
    shell = Column(String(32), nullable=False)
    timeout_seconds = Column(Integer, nullable=False, default=300)
    requires_approval = Column(Boolean, nullable=False, default=False)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=True)
    secret_ref = Column(String(512), nullable=True)


class AutomationExecution(TestBase):
    __tablename__ = "automation_execution"
    id = Column(String(36), primary_key=True)
    script_id = Column(String(64), nullable=False)
    script_version = Column(Integer, nullable=False, default=1)
    requested_by = Column(String(255), nullable=True)
    requested_at = Column(DateTime, nullable=False)
    status = Column(String(20), nullable=False)
    parameter_values = Column(JSON, nullable=False, default=dict)
    rendered_content = Column(Text, nullable=True)
    host_results = Column(JSON, nullable=False, default=list)
    approval_id = Column(String(36), nullable=True)
    shell = Column(String(32), nullable=True)
    timeout_seconds = Column(Integer, nullable=True)


class AutomationSchedule(TestBase):
    __tablename__ = "automation_schedule"
    id = Column(String(36), primary_key=True)
    name = Column(String(120), nullable=False)
    script_id = Column(String(64), nullable=False)
    host_ids = Column(JSON, nullable=False, default=list)
    parameter_values = Column(JSON, nullable=False, default=dict)
    cron = Column(String(100), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    next_run = Column(DateTime, nullable=True)
    last_run = Column(DateTime, nullable=True)
    last_status = Column(String(20), nullable=True)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=True)
    secret_ref = Column(String(512), nullable=True)


class AutomationSecretDelete(TestBase):
    __tablename__ = "automation_secret_delete"
    id = Column(String(36), primary_key=True)
    secret_ref = Column(String(512), nullable=False, unique=True)
    created_at = Column(DateTime, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime, nullable=False)
    warned = Column(Boolean, nullable=False, default=False)


# Passkeys (WebAuthn / FIDO2): the login flow asks whether the user has one
# on every correct password, so the table must exist here.
class UserPasskey(TestBase):
    __tablename__ = "user_passkey"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    user_id = Column(GUID(), nullable=False)
    name = Column(String(100), nullable=False)
    credential_id = Column(String(1400), nullable=False, unique=True)
    public_key = Column(Text, nullable=False)
    sign_count = Column(BigInteger, nullable=False, default=0)
    transports = Column(JSON, nullable=False, default=list)
    aaguid = Column(String(36), nullable=True)
    attestation_format = Column(String(32), nullable=True)
    attestation_object = Column(Text, nullable=True)
    backup_eligible = Column(Boolean, nullable=False, default=False)
    backed_up = Column(Boolean, nullable=False, default=False)
    discoverable = Column(Boolean, nullable=True)
    created_at = Column(DateTime, nullable=False)
    last_used_at = Column(DateTime, nullable=True)
    disabled_at = Column(DateTime, nullable=True)
    disabled_reason = Column(String(40), nullable=True)


class WebAuthnChallenge(TestBase):
    __tablename__ = "webauthn_challenge"
    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    user_id = Column(GUID(), nullable=True)
    purpose = Column(String(20), nullable=False)
    challenge = Column(String(128), nullable=False)
    pending_jti = Column(String(64), nullable=True)
    created_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    consumed_at = Column(DateTime, nullable=True)


class UserPasskeyPreference(TestBase):
    __tablename__ = "user_passkey_preference"
    user_id = Column(GUID(), primary_key=True)
    passwordless_enabled = Column(Boolean, nullable=False, default=False)
    grace_from = Column(DateTime, nullable=True)
    backup_codes_hashed = Column(JSON, nullable=True)
    updated_at = Column(DateTime, nullable=False)
