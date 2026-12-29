# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A failed Ubuntu Pro attach, kept on the host (2026-12-28).

``host.ubuntu_pro_attach_failed_at`` and ``host.ubuntu_pro_attach_error``:
when the last ``ubuntu_pro_attach`` the host answered failed, and the
agent's error.  Both NULL when the last attach succeeded or the host
reports Ubuntu Pro attached.  A recorded failure is shown in the host list
and retried automatically once a day.

Tenant data.  Additive.  Idempotent (add-if-absent / drop-if-present);
identical on SQLite and PostgreSQL.

Revision ID: q185proattachfail
Revises: q184keyhost
"""

from typing import Optional, Sequence, Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q185proattachfail"
down_revision: Union[str, None] = "q184keyhost"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_HOST = "host"


def _columns():
    return (
        sa.Column("ubuntu_pro_attach_failed_at", sa.DateTime(), nullable=True),
        sa.Column("ubuntu_pro_attach_error", sa.String(length=1000), nullable=True),
    )


def _existing() -> Optional[set]:
    """The host table's column names; None when there is no host table."""
    inspector = inspect(op.get_bind())
    if _HOST not in inspector.get_table_names():
        return None
    return {c["name"] for c in inspector.get_columns(_HOST)}


def upgrade() -> None:
    existing = _existing()
    if existing is None:
        return
    for column in _columns():
        if column.name not in existing:
            op.add_column(_HOST, column)


def downgrade() -> None:
    existing = _existing() or set()
    present = [c.name for c in _columns() if c.name in existing]
    if not present:
        return
    with op.batch_alter_table(_HOST) as batch:
        for name in present:
            batch.drop_column(name)
