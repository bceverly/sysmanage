# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The off-site cloud copy after a post-quantum rekey (ROADMAP 28.18, 2026-12-26)

Tenant data.  ``backup_policy`` gains ``rekey_offsite_full_at``: when an
administrator, after the rekey read back with the post-quantum key alone and
having seen the cost, asked for a new full of the repository's dataset in the
off-site cloud copy (backup_rekey_offsite).  The upload plan puts that
dataset first among the night's fulls until a full taken after the read-back
has landed.

Additive. Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q180rekeyoffsite
Revises: q179tenantkey
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q180rekeyoffsite"
down_revision: Union[str, None] = "q179tenantkey"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "backup_policy"
_COLUMN = "rekey_offsite_full_at"


def _columns():
    insp = inspect(op.get_bind())
    if _TABLE not in set(insp.get_table_names()):
        return None
    return {c["name"] for c in insp.get_columns(_TABLE)}


def upgrade() -> None:
    present = _columns()
    if present is not None and _COLUMN not in present:
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.DateTime(), nullable=True))


def downgrade() -> None:
    present = _columns()
    if present is not None and _COLUMN in present:
        with op.batch_alter_table(_TABLE) as batch:
            batch.drop_column(_COLUMN)
