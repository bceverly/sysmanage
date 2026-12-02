# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Recovery at scale (27.2, 2026-12-01).

``backup_recovery``: one restore onto another host, clone, migration,
rebuild over PXE or restore drill, and its steps.  ``backup_drill_policy``:
a host's restore drill schedule.  ``backup_fleet_restore.mode`` /
``install_source_id`` and ``backup_fleet_restore_target.recovery_id``: a
fleet job of rebuilds.  Additive; idempotent; SQLite and PostgreSQL alike.

Revision ID: q126recovery
Revises: q125bootunlock
"""

from typing import Union

import sqlalchemy as sa

from alembic import op

revision: str = "q126recovery"
down_revision: Union[str, None] = "q125bootunlock"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_RECOVERY = "backup_recovery"
_DRILL = "backup_drill_policy"
_FLEET = "backup_fleet_restore"
_FLEET_TARGET = "backup_fleet_restore_target"


def _guid():
    if op.get_bind().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import UUID  # noqa: PLC0415

        return UUID(as_uuid=True)
    return sa.String(36)


def _recovery(guid) -> None:
    op.create_table(
        _RECOVERY,
        sa.Column("id", guid, primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False, index=True),
        sa.Column("state", sa.String(24), nullable=False, index=True),
        sa.Column(
            "source_host_id",
            guid,
            sa.ForeignKey("host.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("policy_id", guid, nullable=True),
        sa.Column("target_host_id", guid, nullable=True),
        sa.Column("new_host_id", guid, nullable=True),
        sa.Column("child_id", guid, nullable=True),
        sa.Column("assignment_id", guid, nullable=True),
        sa.Column("snapshot", sa.String(128), nullable=True),
        sa.Column("name", sa.String(255), nullable=True),
        sa.Column("options", sa.Text(), nullable=True),
        sa.Column("result", sa.Text(), nullable=True),
        sa.Column(
            "source_action", sa.String(16), nullable=False, server_default="leave"
        ),
        sa.Column("source_state", sa.String(24), nullable=True),
        sa.Column("run_id", guid, nullable=True, index=True),
        sa.Column("message", sa.String(500), nullable=True),
        sa.Column("fleet_job_id", guid, nullable=True, index=True),
        sa.Column("requested_by", sa.String(255), nullable=False),
        sa.Column("approved_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
    )


def _drill(guid) -> None:
    op.create_table(
        _DRILL,
        sa.Column("id", guid, primary_key=True),
        sa.Column(
            "host_id",
            guid,
            sa.ForeignKey("host.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
            index=True,
        ),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("interval_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("hypervisor_host_id", guid, nullable=True),
        sa.Column("network", sa.String(80), nullable=True),
        sa.Column("probes", sa.Text(), nullable=True),
        sa.Column("last_started_at", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.String(255), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def _add_columns(inspector, table: str, columns) -> None:
    if table not in set(inspector.get_table_names()):
        return
    have = {c["name"] for c in inspector.get_columns(table)}
    for name, kind in columns:
        if name not in have:
            op.add_column(table, sa.Column(name, kind, nullable=True))


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    guid = _guid()
    if _RECOVERY not in tables:
        _recovery(guid)
    if _DRILL not in tables:
        _drill(guid)
    _add_columns(
        inspector, _FLEET, (("mode", sa.String(16)), ("install_source_id", guid))
    )
    _add_columns(inspector, _FLEET_TARGET, (("recovery_id", guid),))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table, columns in (
        (_FLEET_TARGET, ("recovery_id",)),
        (_FLEET, ("mode", "install_source_id")),
    ):
        if table not in tables:
            continue
        have = {c["name"] for c in inspector.get_columns(table)}
        with op.batch_alter_table(table) as batch:
            for column in columns:
                if column in have:
                    batch.drop_column(column)
    for table in (_DRILL, _RECOVERY):
        if table in tables:
            op.drop_table(table)
