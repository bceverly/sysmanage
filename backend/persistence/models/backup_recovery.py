# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Recovery at scale: a host's backup running somewhere else (ROADMAP 27.2).

Tenant data, like backup policies.

* ``backup_recovery`` -- one multi-step recovery and where it is: a
  whole-host restore onto another enrolled host (``restore_to``, Community),
  a clone or a migration to a virtual machine (``clone`` / ``migrate``), a
  whole-host rebuild over PXE (``rebuild``), or a restore drill (``drill``).
  ``options`` holds what was asked (JSON, never a secret); ``result`` what
  it found (a drill's verdict).  ``run_id`` is the backup run of the step
  under way; ``new_host_id`` / ``child_id`` / ``assignment_id`` name what it
  made.  ``source_action`` is what is done to the source once the new host
  has reported in (leave, shutdown, wipe) and ``source_state`` how that went.
* ``backup_drill_policy`` -- a host's restore drill schedule (Enterprise):
  how often, on which hypervisor host and network, and its probes.
"""

import uuid

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text

from backend.persistence.db import Base
from backend.persistence.models.core import GUID

_HOST_FK = "host.id"


class BackupRecovery(Base):
    """One recovery of a host's backup onto other hardware and its steps."""

    __tablename__ = "backup_recovery"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    # restore_to / clone / migrate / rebuild / drill
    kind = Column(String(16), nullable=False, index=True)
    state = Column(String(24), nullable=False, index=True)
    source_host_id = Column(
        GUID(), ForeignKey(_HOST_FK, ondelete="CASCADE"), nullable=False, index=True
    )
    policy_id = Column(GUID(), nullable=True)
    # The host restored onto, or the hypervisor host a VM is made on.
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
    run_id = Column(GUID(), nullable=True, index=True)
    message = Column(String(500), nullable=True)
    fleet_job_id = Column(GUID(), nullable=True, index=True)
    requested_by = Column(String(255), nullable=False)
    approved_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=False)
    updated_at = Column(DateTime, nullable=False)
    finished_at = Column(DateTime, nullable=True)


class BackupDrillPolicy(Base):
    """A host's restore drills: on a schedule, its newest snapshot cloned
    into a sandbox VM, probed, recorded as restore evidence and destroyed."""

    __tablename__ = "backup_drill_policy"

    id = Column(GUID(), primary_key=True, default=uuid.uuid4)
    host_id = Column(
        GUID(),
        ForeignKey(_HOST_FK, ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    enabled = Column(Boolean, nullable=False, default=True)
    interval_days = Column(Integer, nullable=False, default=30)
    hypervisor_host_id = Column(GUID(), nullable=True)
    network = Column(String(80), nullable=True)
    probes = Column(Text, nullable=True)  # JSON list
    last_started_at = Column(DateTime, nullable=True)
    created_by = Column(String(255), nullable=False)
    updated_at = Column(DateTime, nullable=False)
