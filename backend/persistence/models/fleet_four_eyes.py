# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power, the parts after the bulk requests
(ROADMAP 28.5, Bryan's decisions 2026-12-18).  Tenant data, like hosts.

* ``fleet_command_ledger`` -- each host a person or API key sent a command to
  through a per-host route, and when (services/fleet_rate_hold.py).  The
  sliding window counts distinct hosts per principal here, in the database,
  so every server worker sees the same count.
* ``fleet_schedule_approval`` -- a scheduled job template or update profile
  whose schedule a second person approved, and the fingerprint of what was
  approved (targets, content, schedule).  Its runs go ahead while the
  fingerprint still matches (services/fleet_schedule_approval.py).
"""

import uuid

from sqlalchemy import Column, DateTime, Index, String, UniqueConstraint

from backend.persistence.db import Base
from backend.persistence.models.core import GUID

__all__ = ["FleetCommandLedger", "FleetScheduleApproval"]


class FleetCommandLedger(Base):
    """One command sent to one host through a per-host route."""

    __tablename__ = "fleet_command_ledger"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    # "user:<userid>" or "key:<api key id>"
    principal = Column(String(300), nullable=False)
    host_id = Column(String(36), nullable=False)
    sent_at = Column(DateTime, nullable=False)

    __table_args__ = (
        Index("ix_fleet_command_ledger_principal_sent", "principal", "sent_at"),
    )


class FleetScheduleApproval(Base):
    """The approved fingerprint of one scheduled template or profile."""

    __tablename__ = "fleet_schedule_approval"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    kind = Column(String(16), nullable=False)  # sched_cfg_job / sched_upd_prof
    object_id = Column(String(36), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    approved_by = Column(String(255), nullable=False)
    approved_at = Column(DateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint("kind", "object_id", name="uq_fleet_schedule_approval"),
    )
