# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Backups of hosts that are gone (ROADMAP 28.24).

Deleting a host cascades its backup policy, snapshot catalog and legal holds
out of the database, while its repository stays on the storage host: the
server forgot data it was still storing.  Tenant data, beside the targets:

* ``backup_gone_repository`` -- one repository on a target that no live
  policy owns any more, with what the server knew about it when its owner
  went: the host's name and id, the target and directory, every snapshot
  (name, time, size), the legal holds in force, the size.  ``reason`` says
  how it got here: ``deleted`` (the host was deleted), ``policy`` (its
  backup policy was deleted), ``silent`` (a long-silent host's backups were
  removed) or ``found`` (a scan of the storage found a repository nothing
  owns).  Every reference is soft: the row outlives the host, the policy
  and even the target's storage host.  The snapshot and off-site rows of
  the old policy still cascade away; this row carries what is needed
  instead (one place to read, no nullable foreign keys threaded through a
  dozen queries).  The removal -- done by the storage host's agent, never
  by the server -- is tracked on the row: ``status`` kept ->
  (awaiting_approval) -> (confirming) -> removing -> removed / failed;
  ``absent`` when the storage no longer lists it.
* ``backup_repository_scan`` -- one request to a storage host to list the
  restate repositories under a target's path (restate ``repos``); its id is
  the run id the agent echoes.
"""

import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from backend.persistence.db import Base
from backend.persistence.models.core import GUID


class BackupGoneRepository(Base):
    """A repository on a target whose host (or policy) is gone (28.24)."""

    __tablename__ = "backup_gone_repository"
    __table_args__ = (
        UniqueConstraint("target_id", "repo_dir", name="uq_backup_gone_repository"),
    )

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    # deleted / policy / silent / found
    reason = Column(String(16), nullable=False)
    host_id = Column(GUID(), nullable=True, index=True)
    fqdn = Column(String(255), nullable=True)
    policy_id = Column(GUID(), nullable=True)
    target_id = Column(GUID(), nullable=False, index=True)
    repo_dir = Column(String(255), nullable=False)
    storage_host_id = Column(GUID(), nullable=True)
    repository_path = Column(String(1024), nullable=True)
    encrypted = Column(Boolean, nullable=True)
    # restate's own id of the repository, from a scan; a removal names it.
    repo_id = Column(String(128), nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    # JSON [{name, created_at, bytes, unique_bytes, files, signed}]
    snapshots = Column(Text, nullable=True)
    snapshot_count = Column(Integer, nullable=True)
    oldest_at = Column(DateTime, nullable=True)
    newest_at = Column(DateTime, nullable=True)
    newest_snapshot = Column(String(255), nullable=True)
    repository_bytes = Column(BigInteger, nullable=True)
    # JSON [{id, snapshot, owner, reason, placed_by, placed_at, released_by,
    # released_at}]: legal holds survive their host here, and bind.
    holds = Column(Text, nullable=True)
    host_last_seen = Column(DateTime, nullable=True)
    # What the storage host's agent offered when the owner went (JSON).
    storage_abilities = Column(Text, nullable=True)
    retired_at = Column(DateTime, nullable=False)
    retired_by = Column(String(255), nullable=True)
    notified_at = Column(DateTime, nullable=True)
    status = Column(String(20), nullable=False, default="kept", index=True)
    removal_mode = Column(String(8), nullable=True)  # safe / anyway
    removal_run_id = Column(GUID(), nullable=True, index=True)
    removal_command_id = Column(String(64), nullable=True, index=True)
    removal_request_id = Column(GUID(), nullable=True)
    removal_requested_by = Column(String(255), nullable=True)
    removal_requested_at = Column(DateTime, nullable=True)
    removal_approved_by = Column(String(255), nullable=True)
    removal_finished_at = Column(DateTime, nullable=True)
    removal_message = Column(String(1000), nullable=True)
    bytes_freed = Column(BigInteger, nullable=True)
    updated_at = Column(DateTime, nullable=False)
    # q143: the gone row this one is a copy of (a host's off-site copy on
    # another target, kept with it and counted toward a safe removal).
    copy_of = Column(GUID(), nullable=True, index=True)
    # restate's word from the latest scan: protect guards it (protected
    # snapshots or an append-only top).
    protected = Column(Boolean, nullable=True)
    # SysManage's own protect job ran on it (the policy's storage_protects):
    # a removal may then clear what protect set (restate --even-protected).
    sysmanage_protected = Column(Boolean, nullable=True)
    # JSON: the restate-proxy clients granted it, from the latest scan.
    grants = Column(Text, nullable=True)
    # The first 8 hex of the host id, from the directory's layout
    # (<fqdn>-<host id>): a found repository's only link to its host.
    host_short_id = Column(String(8), nullable=True)
    # The off-site cloud copy's keep-until date the backup managers were
    # last warned about (a warning ahead of the bucket's lifecycle rule).
    expiry_warned_until = Column(DateTime, nullable=True)


class BackupRepositoryScan(Base):
    """One scan of a target's storage path for restate repositories."""

    __tablename__ = "backup_repository_scan"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    target_id = Column(GUID(), nullable=False, index=True)
    storage_host_id = Column(GUID(), nullable=False)
    # queued / running / ok / failed
    status = Column(String(16), nullable=False, default="queued", index=True)
    command_id = Column(String(64), nullable=True, index=True)
    queued_at = Column(DateTime, nullable=False)
    finished_at = Column(DateTime, nullable=True)
    requested_by = Column(String(255), nullable=True)
    message = Column(String(1000), nullable=True)
    found = Column(Integer, nullable=True)
    unowned = Column(Integer, nullable=True)
    # q143: restate said some directory could not be read (exit 3): the list
    # may be incomplete, so nothing is taken as absent from it.
    partial = Column(Boolean, nullable=True)
    # JSON [{path, id}]: removals cut off part way; [{path, error}]: what
    # restate could not read.
    leftovers = Column(Text, nullable=True)
    unreadable = Column(Text, nullable=True)
