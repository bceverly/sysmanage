# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Operator-blind backup keys for tenants (ROADMAP 28.5, MULTITENANT_SAAS).

A tenant gives SysManage the PUBLIC half of a key it holds itself; new
repositories of its hosts are encrypted to it, so the operator cannot read
them.  ``backup_tenant_key`` keeps each key the tenant set (and the optional
escrow copy, sealed to the operator's offline escrow key, which the server
cannot open); ``backup_policy.tenant_keyed`` marks a policy whose current
repository is encrypted to the tenant's key.

Additive.  Idempotent (create-if-absent / drop-if-present); identical on
SQLite and PostgreSQL.  A database with no backup tables (the bootstrap
database) is left alone.

Revision ID: q179tenantkey
Revises: q178qbodies
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from backend.persistence.models.core import GUID

revision: str = "q179tenantkey"
down_revision: Union[str, None] = "q178qbodies"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

POLICY = "backup_policy"
COLUMN = "tenant_keyed"
TABLE = "backup_tenant_key"


def _key_columns():
    return (
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("public_key", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("key_kind", sa.String(16), nullable=False),
        sa.Column("uid", sa.String(255), nullable=True),
        sa.Column("saved_at", sa.DateTime(), nullable=False),
        sa.Column("saved_by", sa.String(255), nullable=True),
        sa.Column("lost_key_ack_by", sa.String(255), nullable=True),
        sa.Column("retired_at", sa.DateTime(), nullable=True),
        sa.Column("retired_by", sa.String(255), nullable=True),
        sa.Column("escrow_sealed", sa.Text(), nullable=True),
        sa.Column("escrow_recipient", sa.String(64), nullable=True),
        sa.Column("escrow_saved_at", sa.DateTime(), nullable=True),
        sa.Column("escrow_saved_by", sa.String(255), nullable=True),
    )


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if POLICY not in tables:
        return  # the bootstrap database: no tenant tables
    if TABLE not in tables:
        op.create_table(TABLE, *_key_columns())
    if COLUMN not in {c["name"] for c in inspector.get_columns(POLICY)}:
        op.add_column(
            POLICY,
            sa.Column(COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()),
        )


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
