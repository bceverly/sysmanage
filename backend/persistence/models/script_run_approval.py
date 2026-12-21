# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Script-run approvals of the Pro+ automation engine (ROADMAP 28.5, Bryan's
decision 2026-12-18).  Tenant data, like hosts.

The engine kept approvals in memory, in each server worker separately: an
approval made on one worker was invisible to the others and every pending
one was lost on a restart.  Kept here, every worker sees the same approvals,
they survive a restart, and deciding one locks its row
(services/script_run_approvals.py).  The row also carries what sends the run
from a worker that does not hold it in memory: the rendered script, its
shell and timeout and the hosts held.  A run with a secret parameter has no
rendered script here (``rendered_content`` is NULL) and its secret values are
masked in ``parameter_values``; its rendered script waits in OpenBAO
(``secret_ref``, 2026-12-21) until the run is sent, rejected or expires.
"""

from sqlalchemy import JSON, Column, DateTime, Index, Integer, String, Text

from backend.persistence.db import Base

__all__ = ["ScriptRunApproval"]


class ScriptRunApproval(Base):
    """One script run waiting for (or decided by) a second person."""

    __tablename__ = "script_run_approval"

    # The engine's own ids (uuid4 strings).
    id = Column(String(36), primary_key=True)
    execution_id = Column(String(36), nullable=False)
    script_id = Column(String(64), nullable=False)
    script_name = Column(String(255), nullable=False)
    script_version = Column(Integer, nullable=True)
    requested_by = Column(String(255), nullable=True)
    # Everyone who may not approve it: the requester, and for a scheduled
    # run whoever made the schedule.
    requesters = Column(JSON, nullable=False, default=list)
    requested_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)
    host_ids = Column(JSON, nullable=False, default=list)
    parameter_values = Column(JSON, nullable=False, default=dict)
    rendered_content = Column(Text, nullable=True)
    shell = Column(String(32), nullable=True)
    timeout_seconds = Column(Integer, nullable=True)
    # pending | approved | rejected | cancelled | expired
    status = Column(String(16), nullable=False, default="pending")
    approver = Column(String(255), nullable=True)
    decided_at = Column(DateTime, nullable=True)
    rejection_reason = Column(Text, nullable=True)
    # OpenBAO path of what sends a run with a secret parameter (2026-12-21).
    secret_ref = Column(String(512), nullable=True)

    __table_args__ = (
        Index("ix_script_run_approval_status_requested", "status", "requested_at"),
    )
