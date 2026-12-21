# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""commercial_antivirus_status.engine_version (2026-12-20).

The antivirus engine's own version (Microsoft Defender's AMEngineVersion,
Defender for Endpoint's engine_version), shown beside the signature version
and age on the host's antivirus details.  NULL from an older agent and for
products that do not report one.

Additive, nullable.  Idempotent; identical on SQLite and PostgreSQL.

Revision ID: q163avengine
Revises: q162vendorstatus
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q163avengine"
down_revision: Union[str, None] = "q162vendorstatus"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

TABLE = "commercial_antivirus_status"
COLUMN = "engine_version"


def _columns(bind) -> set:
    if TABLE not in set(inspect(bind).get_table_names()):
        return set()
    return {column["name"] for column in inspect(bind).get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE not in set(inspect(bind).get_table_names()):
        return
    if COLUMN not in _columns(bind):
        with op.batch_alter_table(TABLE) as batch:
            batch.add_column(sa.Column(COLUMN, sa.String(100), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    if COLUMN in _columns(bind):
        with op.batch_alter_table(TABLE) as batch:
            batch.drop_column(COLUMN)
