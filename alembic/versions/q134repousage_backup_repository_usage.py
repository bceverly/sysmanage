# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backup multi-tenancy: each repository's size, kept after its policy goes
(ROADMAP 27.4 lab, 2026-12-04).

``backup_repository_usage`` -- one row per repository on a target, as last
sized: a deleted policy's repository, or one a host moved away from, stays on
the operator's pool and keeps counting against the tenant's quota until the
storage host no longer lists its directory.  Tenant data.

Additive. Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q134repousage
Revises: q133restatever
"""

from typing import Union

import sqlalchemy as sa

from alembic import op
from backend.persistence.models.core import GUID

revision: str = "q134repousage"
down_revision: Union[str, None] = "q133restatever"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "backup_repository_usage"
_INDEX = "ix_backup_repository_usage_target_id"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "backup_target" not in tables:
        return  # the bootstrap database: no tenant tables
    if _TABLE not in tables:
        op.create_table(
            _TABLE,
            sa.Column("id", GUID(), primary_key=True),
            sa.Column("target_id", GUID(), nullable=False),
            sa.Column("repo_dir", sa.String(255), nullable=False),
            sa.Column("policy_id", GUID(), nullable=True),
            sa.Column("host_id", GUID(), nullable=True),
            sa.Column("bytes", sa.BigInteger(), nullable=True),
            sa.Column("measured_at", sa.DateTime(), nullable=False),
            sa.Column("gone_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint(
                "target_id", "repo_dir", name="uq_backup_repository_usage"
            ),
        )
    indexes = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(_TABLE)}
    if _INDEX not in indexes:
        op.create_index(_INDEX, _TABLE, ["target_id"])


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if _TABLE in set(inspector.get_table_names()):
        indexes = {i["name"] for i in inspector.get_indexes(_TABLE)}
        if _INDEX in indexes:
            op.drop_index(_INDEX, table_name=_TABLE)
        op.drop_table(_TABLE)
