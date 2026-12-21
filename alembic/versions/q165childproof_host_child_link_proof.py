# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Proof behind a child host link (ROADMAP 28.5, Bryan 2026-12-20).

A parent host may claim an approved host that has no parent only when the
VM's MAC address in the parent's child-host list matches one of the child
host's own reported network interfaces; a name match alone claims nothing.

* ``host_child.mac_addresses``: the MAC addresses the parent last reported
  for the VM (JSON list, normalized ``aa:bb:cc:dd:ee:ff``), NULL when the
  hypervisor reports none.
* ``host_child.link_proof``: why ``child_host_id`` was set -- ``mac`` (the
  MAC matched), ``token`` (the child came back with the auto-approve token
  SysManage handed out when it created it).  NULL on links made before this
  revision: such a host is never released on the parent's word.

Additive.  Idempotent; identical on SQLite and PostgreSQL.  A tenant table.

Revision ID: q165childproof
Revises: q164volowner
"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q165childproof"
down_revision: Union[str, None] = "q164volowner"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "host_child"
COLUMNS = (
    ("mac_addresses", sa.Text()),
    ("link_proof", sa.String(16)),
)


def _columns(bind) -> set:
    if TABLE not in inspect(bind).get_table_names():
        return set()
    return {col["name"] for col in inspect(bind).get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE not in inspect(bind).get_table_names():
        return
    have = _columns(bind)
    missing = [(name, kind) for name, kind in COLUMNS if name not in have]
    if not missing:
        return
    with op.batch_alter_table(TABLE) as batch:
        for name, kind in missing:
            batch.add_column(sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    have = _columns(bind)
    present = [name for name, _kind in COLUMNS if name in have]
    if not present:
        return
    with op.batch_alter_table(TABLE) as batch:
        for name in present:
            batch.drop_column(name)
