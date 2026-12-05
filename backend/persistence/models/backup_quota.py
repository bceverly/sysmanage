# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
A tenant's quota on the operator's backup storage pool (ROADMAP 27.4).

Tenant data, in the tenant's own database, beside its backup targets:

* ``backup_quota`` -- one row: the plan's quota and its guaranteed minimum
  retention (snapshots every prune keeps), when to warn (percent of the
  quota) and how long a tenant may stay over it before new captures stop
  (``grace_days``), and what the last metering found: the bytes used, when
  usage first went over (``over_since``), and which state the tenant was
  last told about (``notified_state``).
* ``backup_usage_sample`` -- one row a day: the day's peak and latest usage
  and the quota then, metered from the repository usage report, for
  billing.
* ``backup_repository_usage`` -- each repository on a target as last sized,
  kept after its policy is deleted or moves elsewhere: the data stays on
  the pool, so it counts against the quota until the storage host no longer
  lists its directory (lab, 2026-12-04: deleting a host's policy read 0
  bytes used while 162,928,242 stayed on the pool).

The operator's pool itself (capacity, location, kind) is registry data
(``registry_backup_pool``); ``pool_id`` here is a soft reference to it.
"""

import uuid

from sqlalchemy import BigInteger, Column, DateTime, Integer, String, UniqueConstraint

from backend.persistence.db import Base
from backend.persistence.models.core import GUID


class BackupQuota(Base):
    """The tenant's quota on its backup storage pool."""

    __tablename__ = "backup_quota"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    pool_id = Column(GUID(), nullable=True)
    quota_bytes = Column(BigInteger, nullable=True)
    min_keep_last = Column(Integer, nullable=True)
    alert_percent = Column(Integer, nullable=False, default=90)
    grace_days = Column(Integer, nullable=False, default=7)
    used_bytes = Column(BigInteger, nullable=True)
    metered_at = Column(DateTime, nullable=True)
    over_since = Column(DateTime, nullable=True)
    notified_state = Column(String(16), nullable=True)
    created_at = Column(DateTime, nullable=False)
    created_by = Column(String(255), nullable=True)
    updated_at = Column(DateTime, nullable=False)


class BackupUsageSample(Base):
    """One day's backup storage usage on the pool, for billing."""

    __tablename__ = "backup_usage_sample"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    day = Column(String(10), nullable=False, unique=True)  # YYYY-MM-DD, UTC
    pool_id = Column(GUID(), nullable=True)
    peak_bytes = Column(BigInteger, nullable=True)
    last_bytes = Column(BigInteger, nullable=True)
    quota_bytes = Column(BigInteger, nullable=True)
    updated_at = Column(DateTime, nullable=False)


class BackupRepositoryUsage(Base):
    """One repository's size on a target, as last measured (27.4)."""

    __tablename__ = "backup_repository_usage"
    __table_args__ = (
        UniqueConstraint("target_id", "repo_dir", name="uq_backup_repository_usage"),
    )

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    # Soft references: the row outlives the policy, and the host.
    target_id = Column(GUID(), nullable=False, index=True)
    repo_dir = Column(String(255), nullable=False)
    policy_id = Column(GUID(), nullable=True)
    host_id = Column(GUID(), nullable=True)
    bytes = Column(BigInteger, nullable=True)
    measured_at = Column(DateTime, nullable=False)
    # When the storage host's listing of the target no longer had it: from
    # then on it is not counted (NULL = still there, as far as is known).
    gone_at = Column(DateTime, nullable=True)
