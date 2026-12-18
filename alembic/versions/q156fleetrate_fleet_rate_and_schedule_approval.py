# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power: the per-host command ledger and approved
schedules (ROADMAP 28.5, Bryan's decisions 2026-12-18).

* ``fleet_command_ledger``: each host a person or API key sent a command to
  through a per-host route, and when.  The rate-based hold counts distinct
  hosts per principal over a sliding window here, so every worker agrees.
* ``fleet_schedule_approval``: the fingerprint of a scheduled job template's
  or update profile's targets, content and schedule a second person
  approved; its runs go ahead while the fingerprint matches.

Idempotent; the same on SQLite and PostgreSQL.  The downgrade drops both.

Revision ID: q156fleetrate
Revises: q155sessionchain
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q156fleetrate"
down_revision: Union[str, None] = "q155sessionchain"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

LEDGER = "fleet_command_ledger"
LEDGER_INDEX = "ix_fleet_command_ledger_principal_sent"
APPROVAL = "fleet_schedule_approval"


def _guid(bind):
    if bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import (  # pylint: disable=import-outside-toplevel
            UUID,
        )

        return UUID(as_uuid=True)
    return sa.String(36)


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _indexes(table):
    return {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    bind = op.get_bind()
    tables = _tables()
    if LEDGER not in tables:
        op.create_table(
            LEDGER,
            sa.Column("id", _guid(bind), primary_key=True),
            sa.Column("principal", sa.String(300), nullable=False),
            sa.Column("host_id", sa.String(36), nullable=False),
            sa.Column("sent_at", sa.DateTime(), nullable=False),
        )
    if LEDGER_INDEX not in _indexes(LEDGER):
        op.create_index(LEDGER_INDEX, LEDGER, ["principal", "sent_at"])
    if APPROVAL not in tables:
        op.create_table(
            APPROVAL,
            sa.Column("id", _guid(bind), primary_key=True),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("object_id", sa.String(36), nullable=False),
            sa.Column("fingerprint", sa.String(64), nullable=False),
            sa.Column("approved_by", sa.String(255), nullable=False),
            sa.Column("approved_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "kind", "object_id", name="uq_fleet_schedule_approval"
            ),
        )


def downgrade() -> None:
    tables = _tables()
    if LEDGER in tables:
        if LEDGER_INDEX in _indexes(LEDGER):
            op.drop_index(LEDGER_INDEX, table_name=LEDGER)
        op.drop_table(LEDGER)
    if APPROVAL in tables:
        op.drop_table(APPROVAL)
