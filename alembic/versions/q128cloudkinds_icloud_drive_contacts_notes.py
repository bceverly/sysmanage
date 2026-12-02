# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""More of iCloud: Drive, Contacts, Calendars and Notes (ROADMAP 27.5).

Tenant data, beside the iCloud Photos tables (q78cloudbackup):

* ``cloud_backup_kind`` -- one kind of data an account brings home beside
  Photos (drive / contacts / calendars / notes): its schedule, status,
  Drive's sign-in date and the OpenBAO path of Drive's configuration key,
  the Mac that exports Notes;
* ``cloud_backup_account`` gains ``app_password_ref`` / ``app_password_set_at``
  (the app-specific password Contacts and Calendars use: its OpenBAO path,
  never the password);
* ``cloud_backup_run`` gains ``kind`` (NULL is Photos) and
  ``released_secrets`` (which secrets a run has had, once each);
* ``cloud_backup_enable`` gains ``tools`` (what Enable installed beside
  icloudpd, or why it could not).

Additive. Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q128cloudkinds
Revises: q127cleanuppolicy
"""

from typing import Union

import sqlalchemy as sa

from alembic import op
from backend.persistence.models.core import GUID

revision: str = "q128cloudkinds"
down_revision: Union[str, None] = "q127cleanuppolicy"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_KIND = "cloud_backup_kind"
_INDEXES = (
    ("ix_cloud_backup_kind_account_id", ["account_id"], False),
    ("ix_cloud_backup_kind_account_kind", ["account_id", "kind"], True),
)
_COLUMNS = (
    ("cloud_backup_account", "app_password_ref", lambda: sa.String(512)),
    ("cloud_backup_account", "app_password_set_at", sa.DateTime),
    ("cloud_backup_run", "kind", lambda: sa.String(16)),
    ("cloud_backup_run", "released_secrets", lambda: sa.String(64)),
    ("cloud_backup_enable", "tools", sa.Text),
)


def _kind_columns():
    return (
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("account_id", GUID(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("interval_hours", sa.Integer(), nullable=False, server_default="24"),
        sa.Column("window_start_hour", sa.Integer(), nullable=True),
        sa.Column("state", sa.String(16), nullable=False, server_default="new"),
        sa.Column("state_message", sa.Text(), nullable=True),
        sa.Column("session_created_at", sa.DateTime(), nullable=True),
        sa.Column("session_warned_at", sa.DateTime(), nullable=True),
        sa.Column("secret_ref", sa.String(512), nullable=True),
        sa.Column("export_host_id", GUID(), nullable=True),
        sa.Column("last_good_at", sa.DateTime(), nullable=True),
        sa.Column("items_local", sa.Integer(), nullable=True),
        sa.Column("bytes_local", sa.BigInteger(), nullable=True),
        sa.Column("details", sa.Text(), nullable=True),
        sa.Column("run_requested_at", sa.DateTime(), nullable=True),
        sa.Column("created_by", sa.String(255), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )


def _add_columns(inspector, tables) -> None:
    for table in {table for table, _name, _type in _COLUMNS}:
        if table not in tables:
            continue  # the bootstrap database: no tenant tables
        present = {c["name"] for c in inspector.get_columns(table)}
        wanted = [(n, t) for tb, n, t in _COLUMNS if tb == table and n not in present]
        if not wanted:
            continue
        with op.batch_alter_table(table) as batch:
            for name, kind in wanted:
                batch.add_column(sa.Column(name, kind(), nullable=True))


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "cloud_backup_account" not in tables:
        return  # the bootstrap database: no tenant tables
    if _KIND not in tables:
        op.create_table(_KIND, *_kind_columns())
    indexes = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(_KIND)}
    for name, columns, unique in _INDEXES:
        if name not in indexes:
            op.create_index(name, _KIND, columns, unique=unique)
    _add_columns(inspector, tables)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if _KIND in tables:
        op.drop_table(_KIND)
    for table in {table for table, _name, _type in _COLUMNS}:
        if table not in tables:
            continue
        present = {c["name"] for c in inspector.get_columns(table)}
        gone = [n for tb, n, _t in _COLUMNS if tb == table and n in present]
        if gone:
            with op.batch_alter_table(table) as batch:
                for name in gone:
                    batch.drop_column(name)
