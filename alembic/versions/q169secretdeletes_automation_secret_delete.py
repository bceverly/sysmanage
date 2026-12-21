# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Secret deletes OpenBAO refused, kept to retry (ROADMAP 28.5, 2026-12-21).

``automation_secret_delete``: when the automation engine no longer needs a
secret parameter's value (a held run sent, rejected or expired, a script or
schedule deleted) and OpenBAO cannot delete it, its OpenBAO path is kept
here -- never the value -- and a background tick retries it with backoff
until OpenBAO deletes it or reports it gone.

Idempotent; the same on SQLite and PostgreSQL.  The downgrade drops it.

Revision ID: q169secretdeletes
Revises: q168swchanged
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q169secretdeletes"
down_revision: Union[str, None] = "q168swchanged"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "automation_secret_delete"
INDEXES = {
    "uq_automation_secret_delete_ref": (["secret_ref"], True),
    "ix_automation_secret_delete_due": (["next_attempt_at"], False),
}


def _tables():
    return set(sa.inspect(op.get_bind()).get_table_names())


def _indexes():
    return {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(TABLE)}


def upgrade() -> None:
    if TABLE not in _tables():
        op.create_table(
            TABLE,
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("secret_ref", sa.String(512), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("next_attempt_at", sa.DateTime(), nullable=False),
            sa.Column("warned", sa.Boolean(), nullable=False),
        )
    existing = _indexes()
    for index, (columns, unique) in INDEXES.items():
        if index not in existing:
            op.create_index(index, TABLE, columns, unique=unique)


def downgrade() -> None:
    if TABLE in _tables():
        existing = _indexes()
        for index in INDEXES:
            if index in existing:
                op.drop_index(index, table_name=TABLE)
        op.drop_table(TABLE)
