# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Fleet cleanup policies (ROADMAP 27.8 S5, 2026-12-01).

``package_cleanup_policy`` (a scheduled cleanup of a host group: keep-N
kernels, orphans and caches on or off, a never-remove list, report only or
apply, its fleets), ``package_cleanup_rollout`` (one firing, fleet by
fleet) and, on ``package_cleanup_run``, the rollout and fleet a run belongs
to, what its packages would free and the package cache it measured.
Additive; idempotent and identical on SQLite and PostgreSQL.

Revision ID: q127cleanuppolicy
Revises: q126recovery
"""

from typing import Union

import sqlalchemy as sa

from alembic import op
from backend.persistence.models.core import GUID

revision: str = "q127cleanuppolicy"
down_revision: Union[str, None] = "q126recovery"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_RUN = "package_cleanup_run"
_RUN_COLUMNS = (
    ("rollout_id", GUID),
    ("rollout_stage", sa.Integer),
    ("reclaimable_bytes", sa.BigInteger),
    ("cache_bytes", sa.BigInteger),
    ("cache_status", lambda: sa.String(24)),
)


def _policy():
    return (
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("tag_id", GUID(), nullable=True, index=True),
        sa.Column("cron", sa.String(100), nullable=False),
        sa.Column("mode", sa.String(8), nullable=False, server_default="apply"),
        sa.Column("keep_kernels", sa.Integer(), nullable=False, server_default="2"),
        sa.Column(
            "remove_orphans", sa.Boolean(), nullable=False, server_default=sa.true()
        ),
        sa.Column(
            "clean_caches", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("never_remove", sa.JSON(), nullable=True),
        sa.Column("stages", sa.JSON(), nullable=True),
        sa.Column("max_failure_pct", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_run", sa.DateTime(), nullable=True),
        sa.Column("last_run", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )


def _rollout():
    return (
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("policy_id", GUID(), nullable=True, index=True),
        sa.Column("policy_name", sa.String(120), nullable=False),
        sa.Column("mode", sa.String(8), nullable=False),
        sa.Column("options", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False, index=True),
        sa.Column("stage_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("stages", sa.JSON(), nullable=True),
        sa.Column("triggered_by", sa.String(255), nullable=True),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
        sa.Column("completed_at", sa.DateTime(), nullable=True),
        sa.Column("halt_reason", sa.String(40), nullable=True),
        sa.Column("halt_detail", sa.JSON(), nullable=True),
        sa.Column("halted_at", sa.DateTime(), nullable=True),
        sa.Column("ended_by", sa.String(255), nullable=True),
        sa.Column("end_reason", sa.String(1000), nullable=True),
    )


_TABLES = (
    ("package_cleanup_policy", _policy),
    ("package_cleanup_rollout", _rollout),
)


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for name, columns in _TABLES:
        if name not in tables:
            op.create_table(name, *columns())
    if _RUN in tables:
        present = {c["name"] for c in inspector.get_columns(_RUN)}
        indexes = {i["name"] for i in inspector.get_indexes(_RUN)}
        with op.batch_alter_table(_RUN) as batch:
            for name, kind in _RUN_COLUMNS:
                if name not in present:
                    batch.add_column(sa.Column(name, kind(), nullable=True))
        if "ix_package_cleanup_run_rollout_id" not in indexes:
            op.create_index("ix_package_cleanup_run_rollout_id", _RUN, ["rollout_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if _RUN in tables:
        indexes = {i["name"] for i in inspector.get_indexes(_RUN)}
        if "ix_package_cleanup_run_rollout_id" in indexes:
            op.drop_index("ix_package_cleanup_run_rollout_id", table_name=_RUN)
        present = {c["name"] for c in inspector.get_columns(_RUN)}
        with op.batch_alter_table(_RUN) as batch:
            for name, _kind in reversed(_RUN_COLUMNS):
                if name in present:
                    batch.drop_column(name)
    for name, _columns in reversed(_TABLES):
        if name in tables:
            op.drop_table(name)
