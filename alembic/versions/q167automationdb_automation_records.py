# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The automation engine's scripts, runs and schedules, in the database
(ROADMAP 28.5, Bryan's decision 2026-12-21).

``automation_script``, ``automation_script_version``, ``automation_execution``
and ``automation_schedule``: kept in each server worker's memory until now,
so a script saved on one worker was unknown on the others and everything
was lost on a restart.  Nothing in memory is carried over.

``script_run_approval.secret_ref``: the OpenBAO path of what sends a held
run with a secret parameter, so any worker can approve it.

Idempotent; the same on SQLite and PostgreSQL.  The downgrade drops them.

Revision ID: q167automationdb
Revises: q166secretsdigest
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q167automationdb"
down_revision: Union[str, None] = "q166secretsdigest"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

APPROVALS = "script_run_approval"
SECRET_REF = 512


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _indexes(table):
    return {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(table)}


def _columns(table):
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _script_columns():
    return [
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("shell", sa.String(32), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("requires_approval", sa.Boolean(), nullable=False),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("secret_ref", sa.String(SECRET_REF), nullable=True),
    ]


def _version_columns():
    return [
        sa.Column("script_id", sa.String(36), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("shell", sa.String(32), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("requires_approval", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("secret_ref", sa.String(SECRET_REF), nullable=True),
    ]


def _execution_columns():
    return [
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("script_id", sa.String(64), nullable=False),
        sa.Column("script_version", sa.Integer(), nullable=False),
        sa.Column("requested_by", sa.String(255), nullable=True),
        sa.Column("requested_at", sa.DateTime(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("parameter_values", sa.JSON(), nullable=False),
        sa.Column("rendered_content", sa.Text(), nullable=True),
        sa.Column("host_results", sa.JSON(), nullable=False),
        sa.Column("approval_id", sa.String(36), nullable=True),
        sa.Column("shell", sa.String(32), nullable=True),
        sa.Column("timeout_seconds", sa.Integer(), nullable=True),
    ]


def _schedule_columns():
    return [
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("script_id", sa.String(64), nullable=False),
        sa.Column("host_ids", sa.JSON(), nullable=False),
        sa.Column("parameter_values", sa.JSON(), nullable=False),
        sa.Column("cron", sa.String(100), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("next_run", sa.DateTime(), nullable=True),
        sa.Column("last_run", sa.DateTime(), nullable=True),
        sa.Column("last_status", sa.String(20), nullable=True),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("secret_ref", sa.String(SECRET_REF), nullable=True),
    ]


TABLES = {
    "automation_script": _script_columns,
    "automation_script_version": _version_columns,
    "automation_execution": _execution_columns,
    "automation_schedule": _schedule_columns,
}
INDEXES = {
    "ix_automation_execution_requested": ("automation_execution", ["requested_at"]),
    "ix_automation_execution_script": ("automation_execution", ["script_id"]),
}


def upgrade() -> None:
    existing = _tables()
    for table, columns in TABLES.items():
        if table not in existing:
            op.create_table(table, *columns())
    for index, (table, columns) in INDEXES.items():
        if index not in _indexes(table):
            op.create_index(index, table, columns)
    if APPROVALS in _tables() and "secret_ref" not in _columns(APPROVALS):
        with op.batch_alter_table(APPROVALS) as batch:
            batch.add_column(
                sa.Column("secret_ref", sa.String(SECRET_REF), nullable=True)
            )


def downgrade() -> None:
    if APPROVALS in _tables() and "secret_ref" in _columns(APPROVALS):
        with op.batch_alter_table(APPROVALS) as batch:
            batch.drop_column("secret_ref")
    for index, spec in INDEXES.items():
        table = spec[0]
        if table in _tables() and index in _indexes(table):
            op.drop_index(index, table_name=table)
    for table in reversed(list(TABLES)):
        if table in _tables():
            op.drop_table(table)
