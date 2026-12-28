# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A tenant's key host, and a move onto the tenant's key in place (ROADMAP 28.5)

Tenant data.  ``backup_key_host`` names the one host of the tenant that holds
its backup secret key (installed there by the tenant, never through
SysManage) and what its agent last reported about it; restores, browsing,
full-read verification and drills of repositories encrypted to the tenant's
key run their decrypting step there.  ``backup_policy.tenant_switch_at``
marks a repository moved onto the tenant's key in place through the rekey.

Additive.  Idempotent (create-if-absent / drop-if-present); identical on
SQLite and PostgreSQL.  A database with no backup tables (the bootstrap
database) is left alone.

Revision ID: q184keyhost
Revises: q183malwaredefault
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from backend.persistence.models.core import GUID

revision: str = "q184keyhost"
down_revision: Union[str, None] = "q183malwaredefault"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

POLICY = "backup_policy"
COLUMN = "tenant_switch_at"
TABLE = "backup_key_host"


def _columns():
    return (
        sa.Column("id", GUID(), primary_key=True),
        sa.Column(
            "host_id",
            GUID(),
            sa.ForeignKey("host.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("set_at", sa.DateTime(), nullable=False),
        sa.Column("set_by", sa.String(255), nullable=True),
        sa.Column("checked_at", sa.DateTime(), nullable=True),
        sa.Column("key_state", sa.String(16), nullable=True),
        sa.Column("key_id", sa.Text(), nullable=True),
        sa.Column("key_kind", sa.Text(), nullable=True),
        sa.Column("abilities", sa.Text(), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
    )


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if POLICY not in tables:
        return  # the bootstrap database: no tenant tables
    if TABLE not in tables and "host" in tables:
        op.create_table(TABLE, *_columns())
    if COLUMN not in {c["name"] for c in inspector.get_columns(POLICY)}:
        op.add_column(POLICY, sa.Column(COLUMN, sa.DateTime(), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if POLICY in tables and COLUMN in {
        c["name"] for c in inspector.get_columns(POLICY)
    }:
        with op.batch_alter_table(POLICY) as batch:
            batch.drop_column(COLUMN)
    if TABLE in tables:
        op.drop_table(TABLE)
