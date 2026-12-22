# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""add federation_request_nonce (ROADMAP 28.4)

The nonces of accepted version-2 federation signatures were remembered in
process memory, so a captured request replayed to another uvicorn worker,
or after a restart, inside the clock-skew window was accepted again.  This
table is the shared memory: the primary key makes a claim atomic across
workers, and expired rows are pruned by the claim itself.

Additive. Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q171fedreqnonce
Revises: q170alerthostnull
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q171fedreqnonce"
down_revision: Union[str, None] = "q170alerthostnull"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "federation_request_nonce"
_INDEX = "ix_federation_request_nonce_expires_at"


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if _TABLE not in inspector.get_table_names():
        op.create_table(
            _TABLE,
            sa.Column("nonce", sa.String(length=64), primary_key=True),
            sa.Column("expires_at", sa.BigInteger(), nullable=False),
        )
    if _INDEX not in {i["name"] for i in inspect(op.get_bind()).get_indexes(_TABLE)}:
        op.create_index(_INDEX, _TABLE, ["expires_at"])


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    if _TABLE not in inspector.get_table_names():
        return
    if _INDEX in {i["name"] for i in inspector.get_indexes(_TABLE)}:
        op.drop_index(_INDEX, table_name=_TABLE)
    op.drop_table(_TABLE)
