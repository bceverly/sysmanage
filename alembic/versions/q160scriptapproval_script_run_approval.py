# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Script-run approvals of the Pro+ automation engine, in the database
(ROADMAP 28.5, Bryan's decision 2026-12-18).

``script_run_approval``: one script run waiting for, or decided by, a second
person.  The engine kept these in each server worker's memory; here every
worker sees them and they survive a restart.  Approvals pending in memory
when the server is upgraded are not carried over.

Idempotent; the same on SQLite and PostgreSQL.  The downgrade drops it.

Revision ID: q160scriptapproval
Revises: q159otlptls
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q160scriptapproval"
down_revision: Union[str, None] = "q159otlptls"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "script_run_approval"
INDEX = "ix_script_run_approval_status_requested"


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _indexes(table):
    return {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    if TABLE not in _tables():
        op.create_table(
            TABLE,
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("execution_id", sa.String(36), nullable=False),
            sa.Column("script_id", sa.String(64), nullable=False),
            sa.Column("script_name", sa.String(255), nullable=False),
            sa.Column("script_version", sa.Integer(), nullable=True),
            sa.Column("requested_by", sa.String(255), nullable=True),
            sa.Column("requesters", sa.JSON(), nullable=False),
            sa.Column("requested_at", sa.DateTime(), nullable=False),
            sa.Column("expires_at", sa.DateTime(), nullable=False),
            sa.Column("host_ids", sa.JSON(), nullable=False),
            sa.Column("parameter_values", sa.JSON(), nullable=False),
            sa.Column("rendered_content", sa.Text(), nullable=True),
            sa.Column("shell", sa.String(32), nullable=True),
            sa.Column("timeout_seconds", sa.Integer(), nullable=True),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("approver", sa.String(255), nullable=True),
            sa.Column("decided_at", sa.DateTime(), nullable=True),
            sa.Column("rejection_reason", sa.Text(), nullable=True),
        )
    if INDEX not in _indexes(TABLE):
        op.create_index(INDEX, TABLE, ["status", "requested_at"])


def downgrade() -> None:
    if TABLE in _tables():
        if INDEX in _indexes(TABLE):
            op.drop_index(INDEX, table_name=TABLE)
        op.drop_table(TABLE)
