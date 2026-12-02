# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backup multi-tenancy: a tenant's quota on the operator's pool (ROADMAP 27.4).

Tenant data, beside the backup targets:

* ``backup_target`` gains ``pool_id`` -- the operator's backup storage pool
  this target is the tenant's directory on (a soft reference to
  ``registry_backup_pool``, which lives in the registry partition);
* ``backup_quota`` -- the tenant's quota, its guaranteed minimum retention,
  when to warn, the grace period, and what the last metering found;
* ``backup_usage_sample`` -- one row a day of metered usage, for billing.

Additive. Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q129backuppool
Revises: q128cloudkinds
"""

from typing import Union

import sqlalchemy as sa

from alembic import op
from backend.persistence.models.core import GUID

revision: str = "q129backuppool"
down_revision: Union[str, None] = "q128cloudkinds"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TARGET = "backup_target"
_QUOTA = "backup_quota"
_SAMPLE = "backup_usage_sample"


def _quota_columns():
    return (
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("pool_id", GUID(), nullable=True),
        sa.Column("quota_bytes", sa.BigInteger(), nullable=True),
        sa.Column("min_keep_last", sa.Integer(), nullable=True),
        sa.Column("alert_percent", sa.Integer(), nullable=False, server_default="90"),
        sa.Column("grace_days", sa.Integer(), nullable=False, server_default="7"),
        sa.Column("used_bytes", sa.BigInteger(), nullable=True),
        sa.Column("metered_at", sa.DateTime(), nullable=True),
        sa.Column("over_since", sa.DateTime(), nullable=True),
        sa.Column("notified_state", sa.String(16), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def _sample_columns():
    return (
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("day", sa.String(10), nullable=False, unique=True),
        sa.Column("pool_id", GUID(), nullable=True),
        sa.Column("peak_bytes", sa.BigInteger(), nullable=True),
        sa.Column("last_bytes", sa.BigInteger(), nullable=True),
        sa.Column("quota_bytes", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if _TARGET not in tables:
        return  # the bootstrap database: no tenant tables
    columns = {c["name"] for c in inspector.get_columns(_TARGET)}
    if "pool_id" not in columns:
        with op.batch_alter_table(_TARGET) as batch:
            batch.add_column(sa.Column("pool_id", GUID(), nullable=True))
    if _QUOTA not in tables:
        op.create_table(_QUOTA, *_quota_columns())
    if _SAMPLE not in tables:
        op.create_table(_SAMPLE, *_sample_columns())


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table in (_SAMPLE, _QUOTA):
        if table in tables:
            op.drop_table(table)
    if _TARGET in tables:
        columns = {c["name"] for c in inspector.get_columns(_TARGET)}
        if "pool_id" in columns:
            with op.batch_alter_table(_TARGET) as batch:
                batch.drop_column("pool_id")
