# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""add_backup_pool

Backup multi-tenancy (ROADMAP 27.4): the operator's backup storage pools
and each tenant's place on one.

* ``registry_backup_pool`` -- the operator's capacity, location and kind
  (``shared``: one filesystem with a directory per tenant; ``dedicated``:
  separate storage per tenant), where tenants' directories go and how hosts
  reach them, and the defaults a new tenant gets.
* ``registry_backup_pool_tenant`` -- a tenant's directory on a pool, the
  target made for it in the tenant's database (soft reference), and what
  happens to its backups when the tenant is removed.

The tenant's quota and usage are tenant data (``backup_quota``, tenant
chain); only the operator's side is here.

Eleventh migration in the **registry** chain (chains off ``r10registry``).
Idempotent and identical on SQLite (test) + PostgreSQL (prod).

Revision ID: r11registry
Revises: r10registry
Create Date: 2026-12-01
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from backend.persistence.models.core import GUID

revision: str = "r11registry"
down_revision: Union[str, None] = "r10registry"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_POOL = "registry_backup_pool"
_MEMBER = "registry_backup_pool_tenant"
_INDEX = "ix_registry_backup_pool_tenant_pool"


def _pool_columns():
    return (
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(255), nullable=False, unique=True),
        sa.Column("location", sa.String(255), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False, server_default="shared"),
        sa.Column("capacity_bytes", sa.BigInteger(), nullable=True),
        sa.Column("storage_root", sa.String(1024), nullable=False),
        sa.Column("host_mount_point", sa.String(1024), nullable=False),
        sa.Column("zfs_dataset_root", sa.String(255), nullable=True),
        sa.Column("seal_mode", sa.String(16), nullable=False, server_default="none"),
        sa.Column("transport", sa.String(16), nullable=False, server_default="proxy"),
        sa.Column("proxy_port", sa.Integer(), nullable=True),
        sa.Column(
            "is_default", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("default_quota_bytes", sa.BigInteger(), nullable=True),
        sa.Column("default_min_keep_last", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def _member_columns():
    return (sa.Column(
        "id", GUID(), primary_key=True, nullable=False
    ), sa.Column("pool_id", GUID(), sa.ForeignKey(
        f"{_POOL}.id", ondelete="CASCADE"
    ), nullable=False,
    ),  # fmt: skip
     sa.Column(
        "tenant_id",
        GUID(),
        sa.ForeignKey("registry_tenant.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        ),  # fmt: skip
        sa.Column("namespace", sa.String(255), nullable=False),
        sa.Column("storage_path", sa.String(1024), nullable=False),
        sa.Column("target_id", GUID(), nullable=True),
        sa.Column("removal_choice", sa.String(16), nullable=True),
        sa.Column("removal_decided_at", sa.DateTime(), nullable=True),
        sa.Column("removal_decided_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.UniqueConstraint(
            "pool_id", "namespace", name="uq_registry_backup_pool_tenant_namespace"
        ),
    )


def upgrade() -> None:
    """Create both tables and the pool index (idempotent)."""
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())
    if "registry_tenant" not in existing:
        return  # a shared/tenant-only database: no registry partition here
    if _POOL not in existing:
        op.create_table(_POOL, *_pool_columns())
    if _MEMBER not in existing:
        op.create_table(_MEMBER, *_member_columns())
    indexes = {idx["name"] for idx in sa.inspect(bind).get_indexes(_MEMBER)}
    if _INDEX not in indexes:
        op.create_index(_INDEX, _MEMBER, ["pool_id"], unique=False)


def downgrade() -> None:
    """Drop both tables (idempotent)."""
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if _MEMBER in existing:
        op.drop_table(_MEMBER)
    if _POOL in existing:
        op.drop_table(_POOL)
