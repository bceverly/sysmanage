# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Scripts, their versions, runs and schedules of the Pro+ automation engine
(ROADMAP 28.5, Bryan's decision 2026-12-21).  Tenant data, like hosts.

The engine kept these in each server worker's memory: a script saved on one
worker was unknown on the others, a run's results updated only the worker
that processed them, a schedule fired only on the worker that held it, and
all of it was lost on a restart.  Kept here, every worker sees the same
state (services/automation_records.py).

No secret is ever stored here in clear.  A ``secret`` parameter's value -- a
script's default, a schedule's value, a run waiting for approval -- is in
OpenBAO (services/automation_secrets.py); the row keeps the mask
``********`` in its place and ``secret_ref``, the OpenBAO path.  A run with a
secret parameter is stored without its rendered script.
"""

from sqlalchemy import JSON, Boolean, Column, DateTime, Index, Integer, String, Text

from backend.persistence.db import Base

__all__ = [
    "AutomationScript",
    "AutomationScriptVersion",
    "AutomationExecution",
    "AutomationSchedule",
    "AutomationSecretDelete",
]

_SECRET_REF = 512


class AutomationScript(Base):
    """The current version of a saved script."""

    __tablename__ = "automation_script"

    id = Column(String(36), primary_key=True)
    name = Column(String(120), nullable=False)
    description = Column(Text, nullable=True)
    shell = Column(String(32), nullable=False)
    content = Column(Text, nullable=False)
    # Parameter declarations; a secret parameter's default is masked.
    parameters = Column(JSON, nullable=False, default=list)
    timeout_seconds = Column(Integer, nullable=False, default=300)
    requires_approval = Column(Boolean, nullable=False, default=False)
    tags = Column(JSON, nullable=False, default=list)
    version = Column(Integer, nullable=False, default=1)
    created_by = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=True)
    secret_ref = Column(String(_SECRET_REF), nullable=True)


class AutomationScriptVersion(Base):
    """An earlier version of a saved script, kept when it is edited."""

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
    secret_ref = Column(String(_SECRET_REF), nullable=True)


class AutomationExecution(Base):
    """One run of a script on one or more hosts, with each host's result."""

    __tablename__ = "automation_execution"

    id = Column(String(36), primary_key=True)
    script_id = Column(String(64), nullable=False)
    script_version = Column(Integer, nullable=False, default=1)
    requested_by = Column(String(255), nullable=True)
    requested_at = Column(DateTime, nullable=False)
    status = Column(String(20), nullable=False)
    parameter_values = Column(JSON, nullable=False, default=dict)
    # NULL for a run with a secret parameter.
    rendered_content = Column(Text, nullable=True)
    host_results = Column(JSON, nullable=False, default=list)
    approval_id = Column(String(36), nullable=True)
    shell = Column(String(32), nullable=True)
    timeout_seconds = Column(Integer, nullable=True)

    __table_args__ = (
        Index("ix_automation_execution_requested", "requested_at"),
        Index("ix_automation_execution_script", "script_id"),
    )


class AutomationSchedule(Base):
    """A script run on a cron schedule."""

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
    secret_ref = Column(String(_SECRET_REF), nullable=True)


class AutomationSecretDelete(Base):
    """A secret value OpenBAO could not delete when it was no longer needed
    (ROADMAP 28.5, 2026-12-21): only its OpenBAO path, never the value.
    Retried with backoff until OpenBAO deletes it or reports it gone
    (services/automation_secret_deletes.py)."""

    __tablename__ = "automation_secret_delete"

    id = Column(String(36), primary_key=True)
    secret_ref = Column(String(_SECRET_REF), nullable=False)
    created_at = Column(DateTime, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    next_attempt_at = Column(DateTime, nullable=False)
    # A failed retry is logged at warning once per row, then quietly.
    warned = Column(Boolean, nullable=False, default=False)

    __table_args__ = (
        Index("uq_automation_secret_delete_ref", "secret_ref", unique=True),
        Index("ix_automation_secret_delete_due", "next_attempt_at"),
    )
