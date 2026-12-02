# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Package and kernel hygiene (ROADMAP 27.8).  Tenant data, like hosts.

* ``host_kernel_boot`` -- one row per boot the agent reported: when the
  host booted and which kernel it ran.  A kernel is PROVEN once a boot on it
  stayed up and checked in for ``kernel_boots.PROVEN_AFTER``; installed is
  never known good.  The old-kernel cleanup never removes the newest proven
  kernel, so a host that reboots into a new kernel keeps the one it last
  booted successfully until the new one has proven itself (Bryan,
  2026-11-27: Livepatch may be what keeps the old one safe).
* ``package_cleanup_run`` -- every cleanup asked of a host: a plan (what
  would be removed, and each kernel kept and why) or an apply (exactly the
  approved list).  Its id is the ``run_id`` the agent echoes.
* ``package_cleanup_policy`` -- a scheduled cleanup for a host group (27.8
  S5): keep-N kernels, orphans and caches on or off, a never-remove list,
  report only or apply, and the fleets it rolls out through.
* ``package_cleanup_rollout`` -- one firing of a policy, fleet by fleet:
  the first fleet must clean up and prove itself before the next starts.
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
    UniqueConstraint,
)

from backend.persistence.db import Base
from backend.persistence.models.core import GUID


class HostKernelBoot(Base):
    """One boot of a host, and the kernel it ran."""

    __tablename__ = "host_kernel_boot"
    __table_args__ = (
        UniqueConstraint("host_id", "boot_time", name="uq_host_kernel_boot"),
    )

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(GUID(), nullable=False, index=True)
    boot_time = Column(DateTime, nullable=False)
    kernel_release = Column(String(128), nullable=False)
    first_seen_at = Column(DateTime, nullable=False)
    last_seen_at = Column(DateTime, nullable=False)
    proven_at = Column(DateTime, nullable=True)


class PackageCleanupRun(Base):
    """One plan or apply of the package and kernel cleanup on one host."""

    __tablename__ = "package_cleanup_run"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(GUID(), nullable=False, index=True)
    mode = Column(String(8), nullable=False)  # plan | apply
    # queued, planned, done, refused, failed, unsupported, boot_path_broken
    status = Column(String(20), nullable=False, index=True)
    trigger = Column(
        String(16), nullable=False, default="manual"
    )  # manual | auto_update | policy
    requested_by = Column(String(255), nullable=True)
    protected = Column(JSON, nullable=True)  # [{release, reason}]
    approved = Column(JSON, nullable=True)  # package names (apply)
    packages = Column(JSON, nullable=True)  # [{name, kernel, reason}]
    kept = Column(JSON, nullable=True)  # [{name, kernel, reason}]
    running_kernel = Column(String(128), nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False)
    completed_at = Column(DateTime, nullable=True)
    # 27.8 S5: the policy rollout (and fleet) this run belongs to, what its
    # packages would free, and the package cache (measured; cleaned or not).
    rollout_id = Column(GUID(), nullable=True, index=True)
    rollout_stage = Column(Integer, nullable=True)
    reclaimable_bytes = Column(BigInteger, nullable=True)
    cache_bytes = Column(BigInteger, nullable=True)
    cache_status = Column(String(24), nullable=True)


def _iso(value):
    return value.isoformat() if value else None


class PackageCleanupPolicy(Base):
    """A scheduled cleanup of a host group (27.8 S5, Pro+).

    ``tag_id`` None covers every approved host.  ``never_remove`` is a list
    of package-name globs; ``stages`` the fleets, in order, as
    ``[{"name", "tag_id", "soak_minutes"}]`` (the first is the canary)."""

    __tablename__ = "package_cleanup_policy"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    name = Column(String(120), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    tag_id = Column(GUID(), nullable=True, index=True)
    cron = Column(String(100), nullable=False)
    mode = Column(String(8), nullable=False, default="apply")  # apply | report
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

    def to_dict(self):
        return {
            "id": str(self.id), "name": self.name, "enabled": bool(self.enabled),
            "tag_id": str(self.tag_id) if self.tag_id else None, "cron": self.cron,
            "mode": self.mode, "keep_kernels": self.keep_kernels,
            "remove_orphans": bool(self.remove_orphans),
            "clean_caches": bool(self.clean_caches),
            "never_remove": list(self.never_remove or []),
            "stages": list(self.stages or []),
            "max_failure_pct": self.max_failure_pct or 0,
            "next_run": _iso(self.next_run), "last_run": _iso(self.last_run),
            "created_by": self.created_by, "created_at": _iso(self.created_at),
            "updated_at": _iso(self.updated_at),
        }  # fmt: skip


class PackageCleanupRollout(Base):
    """One firing of a cleanup policy, fleet by fleet (27.8 S5).

    ``stages`` as the automatic updates' rollouts keep them: ``[{"name",
    "tag_id", "soak_minutes", "host_ids", "remaining", "status",
    "started_at", "finished_at", "counts", "forced"}]``; ``mode`` and
    ``options`` are the policy's as it fired, so an edit made while it runs
    changes the next one, not this one."""

    __tablename__ = "package_cleanup_rollout"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    policy_id = Column(GUID(), nullable=True, index=True)
    policy_name = Column(String(120), nullable=False)
    mode = Column(String(8), nullable=False)
    options = Column(JSON, nullable=True)
    status = Column(String(16), nullable=False, index=True)
    stage_index = Column(Integer, nullable=False, default=0)
    stages = Column(JSON, nullable=True)
    triggered_by = Column(String(255), nullable=True)  # None = the schedule
    started_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    halt_reason = Column(String(40), nullable=True)
    halt_detail = Column(JSON, nullable=True)
    halted_at = Column(DateTime, nullable=True)
    ended_by = Column(String(255), nullable=True)
    end_reason = Column(String(1000), nullable=True)

    def to_dict(self):
        return {
            "id": str(self.id),
            "policy_id": str(self.policy_id) if self.policy_id else None,
            "policy_name": self.policy_name, "mode": self.mode,
            "options": self.options or {}, "status": self.status,
            "stage_index": self.stage_index, "stages": self.stages or [],
            "triggered_by": self.triggered_by, "started_at": _iso(self.started_at),
            "updated_at": _iso(self.updated_at), "completed_at": _iso(self.completed_at),
            "halt_reason": self.halt_reason, "halt_detail": self.halt_detail or {},
            "halted_at": _iso(self.halted_at), "ended_by": self.ended_by,
            "end_reason": self.end_reason,
        }  # fmt: skip
