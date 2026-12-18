# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Retire the NFS backup transport, step 2: drop the NFS-only columns (ROADMAP 28.10).

Step 1 (2026-12-13) made restate-proxy the only transport and stopped reading
these columns; this release drops them (expand-contract):

* ``backup_policy``: ``storage_client_address`` (q56), ``storage_nfs_path``
  (q57), ``previous_nfs_path``;
* ``backup_reach``: ``local_port``, ``peers_command_id`` (and its index),
  ``seen_as``, ``nat_checked_at`` (q81, the NAT check over NFS);
* ``backup_target.transport``'s server default becomes ``proxy`` (q84 made
  it ``nfs``).

It refuses while any target still uses NFS: such a target's hosts are not
backed up until it is switched, and dropping the columns would lose the paths
a switch back would need.  A packaged upgrade starts the server anyway and
shows the database as behind; the refusal says how to switch and migrate.

Idempotent; safe on SQLite + PostgreSQL.  The downgrade adds the columns back
empty (their values are gone) and restores the ``nfs`` default.

Revision ID: q150nfsdrop
Revises: q149userlang
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q150nfsdrop"
down_revision: Union[str, None] = "q149userlang"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TARGET = "backup_target"
_POLICY = "backup_policy"
_REACH = "backup_reach"
_INDEX = "ix_backup_reach_peers_command_id"
_POLICY_COLUMNS = (
    sa.Column("storage_client_address", sa.String(64), nullable=True),
    sa.Column("storage_nfs_path", sa.String(1024), nullable=True),
    sa.Column("previous_nfs_path", sa.String(1024), nullable=True),
)
_REACH_COLUMNS = (
    sa.Column("local_port", sa.Integer(), nullable=True),
    sa.Column("peers_command_id", sa.String(36), nullable=True),
    sa.Column("seen_as", sa.String(255), nullable=True),
    sa.Column("nat_checked_at", sa.DateTime(), nullable=True),
)

REFUSAL = (
    "This database still has {count} backup target(s) using NFS: {names}.\n"
    "This release removes NFS for good, so this migration stopped before "
    "changing anything.  These targets' hosts are not backed up until they "
    "are switched.\n"
    "Fix:\n"
    "  1) Start SysManage if it is not running (make start on a source "
    "install).\n"
    "  2) In the web UI open Backups, then the Storage tab.  Each target named "
    'above shows a red "Switch to restate-proxy" button: click it, enter the '
    "proxy address hosts reach and save.\n"
    "  3) Run the migration again: sudo sysmanage-migrate (or make migrate on a "
    "source install)."
)


def _columns(inspector, table: str) -> set:
    return {c["name"] for c in inspector.get_columns(table)}


def _refuse_nfs_targets(bind, inspector) -> None:
    if "transport" not in _columns(inspector, _TARGET):
        return
    rows = bind.execute(
        sa.text(
            f"SELECT name FROM {_TARGET} WHERE transport = 'nfs'"
        )  # nosec B608  # fixed table name
    ).fetchall()
    if rows:
        names = ", ".join(sorted(str(row[0]) for row in rows))
        raise RuntimeError(REFUSAL.format(count=len(rows), names=names))


def _drop(inspector, table: str, columns) -> None:
    have = _columns(inspector, table)
    names = [c.name for c in columns if c.name in have]
    if names:
        with op.batch_alter_table(table) as batch:
            for name in names:
                batch.drop_column(name)


def _add(inspector, table: str, columns) -> None:
    have = _columns(inspector, table)
    for column in columns:
        if column.name not in have:
            op.add_column(table, column.copy())


def _set_default(default: str) -> None:
    with op.batch_alter_table(_TARGET) as batch:
        batch.alter_column(
            "transport",
            existing_type=sa.String(16),
            existing_nullable=False,
            server_default=default,
        )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    tables = set(inspector.get_table_names())
    if _TARGET not in tables:
        return  # the bootstrap database: no tenant tables
    _refuse_nfs_targets(bind, inspector)
    if _POLICY in tables:
        _drop(inspector, _POLICY, _POLICY_COLUMNS)
    if _REACH in tables:
        if _INDEX in {i["name"] for i in inspector.get_indexes(_REACH)}:
            op.drop_index(_INDEX, table_name=_REACH)
        _drop(inspect(bind), _REACH, _REACH_COLUMNS)
    _set_default("proxy")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    tables = set(inspector.get_table_names())
    if _TARGET not in tables:
        return
    if _POLICY in tables:
        _add(inspector, _POLICY, _POLICY_COLUMNS)
    if _REACH in tables:
        _add(inspector, _REACH, _REACH_COLUMNS)
        if _INDEX not in {i["name"] for i in inspect(bind).get_indexes(_REACH)}:
            op.create_index(_INDEX, _REACH, ["peers_command_id"])
    _set_default("nfs")
