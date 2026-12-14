# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backups of hosts that are gone (ROADMAP 28.24).

``backup_gone_repository`` (a repository on a target whose host or policy is
gone, with the snapshots, holds and size the server knew, and its removal),
``backup_repository_scan`` (a storage host asked to list the repositories
under a target), and ``backup_policy.silent_notified_at`` (when the backup
managers were told a host has been silent too long).  Additive only;
idempotent and identical on SQLite and PostgreSQL.

Revision ID: q142gonebackups
Revises: q141obsdpkgname
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op
from backend.persistence.models.core import GUID

revision: str = "q142gonebackups"
down_revision: Union[str, None] = "q141obsdpkgname"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

POLICY = "backup_policy"
COLUMN = "silent_notified_at"


def _gone():
    return (
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("reason", sa.String(16), nullable=False),
        sa.Column("host_id", GUID(), nullable=True, index=True),
        sa.Column("fqdn", sa.String(255), nullable=True),
        sa.Column("policy_id", GUID(), nullable=True),
        sa.Column("target_id", GUID(), nullable=False, index=True),
        sa.Column("repo_dir", sa.String(255), nullable=False),
        sa.Column("storage_host_id", GUID(), nullable=True),
        sa.Column("repository_path", sa.String(1024), nullable=True),
        sa.Column("encrypted", sa.Boolean(), nullable=True),
        sa.Column("repo_id", sa.String(128), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(), nullable=True),
        sa.Column("snapshots", sa.Text(), nullable=True),
        sa.Column("snapshot_count", sa.Integer(), nullable=True),
        sa.Column("oldest_at", sa.DateTime(), nullable=True),
        sa.Column("newest_at", sa.DateTime(), nullable=True),
        sa.Column("newest_snapshot", sa.String(255), nullable=True),
        sa.Column("repository_bytes", sa.BigInteger(), nullable=True),
        sa.Column("holds", sa.Text(), nullable=True),
        sa.Column("host_last_seen", sa.DateTime(), nullable=True),
        sa.Column("storage_abilities", sa.Text(), nullable=True),
        sa.Column("retired_at", sa.DateTime(), nullable=False),
        sa.Column("retired_by", sa.String(255), nullable=True),
        sa.Column("notified_at", sa.DateTime(), nullable=True),
        sa.Column(
            "status", sa.String(20), nullable=False, server_default="kept", index=True
        ),
        sa.Column("removal_mode", sa.String(8), nullable=True),
        sa.Column("removal_run_id", GUID(), nullable=True, index=True),
        sa.Column("removal_command_id", sa.String(64), nullable=True, index=True),
        sa.Column("removal_request_id", GUID(), nullable=True),
        sa.Column("removal_requested_by", sa.String(255), nullable=True),
        sa.Column("removal_requested_at", sa.DateTime(), nullable=True),
        sa.Column("removal_approved_by", sa.String(255), nullable=True),
        sa.Column("removal_finished_at", sa.DateTime(), nullable=True),
        sa.Column("removal_message", sa.String(1000), nullable=True),
        sa.Column("bytes_freed", sa.BigInteger(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("target_id", "repo_dir", name="uq_backup_gone_repository"),
    )


def _scan():
    return (
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("target_id", GUID(), nullable=False, index=True),
        sa.Column("storage_host_id", GUID(), nullable=False),
        sa.Column(
            "status", sa.String(16), nullable=False, server_default="queued", index=True
        ),
        sa.Column("command_id", sa.String(64), nullable=True, index=True),
        sa.Column("queued_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("requested_by", sa.String(255), nullable=True),
        sa.Column("message", sa.String(1000), nullable=True),
        sa.Column("found", sa.Integer(), nullable=True),
        sa.Column("unowned", sa.Integer(), nullable=True),
    )


_TABLES = (
    ("backup_gone_repository", _gone),
    ("backup_repository_scan", _scan),
)


def _policy_columns(inspector):
    if POLICY not in inspector.get_table_names():
        return None
    return {column["name"] for column in inspector.get_columns(POLICY)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for name, columns in _TABLES:
        if name not in tables:
            op.create_table(name, *columns())
    have = _policy_columns(inspector)
    if have is not None and COLUMN not in have:
        op.add_column(POLICY, sa.Column(COLUMN, sa.DateTime(), nullable=True))


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    have = _policy_columns(inspector)
    if have is not None and COLUMN in have:
        with op.batch_alter_table(POLICY) as batch:
            batch.drop_column(COLUMN)
    tables = set(inspector.get_table_names())
    for name, _columns in reversed(_TABLES):
        if name in tables:
            op.drop_table(name)
