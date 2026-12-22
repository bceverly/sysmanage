# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""OpenBAO unseal material escrow: the confirmed fingerprint (2026-12-22)

OpenBAO's init.json (unseal or recovery key and root token) is left out of
the server's own backup on purpose, so a restore after a total loss needs the
operator's escrowed copy.  Production's init.json was rewritten on 2026-12-19
and nothing said the saved copy might be stale.  ``server_configuration``
gains the SHA-256 of the material the operator last confirmed saving (a
fingerprint, never the content), who confirmed it and when; the server warns
while there is none or the current material differs
(``backend/services/openbao_escrow.py``).

Additive. Idempotent; safe on SQLite + PostgreSQL.  A database without
``server_configuration`` is left alone.

Revision ID: q174unsealescrow
Revises: q173mqsecrets
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q174unsealescrow"
down_revision: Union[str, None] = "q173mqsecrets"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "server_configuration"
_COLUMNS = (
    ("openbao_unseal_fingerprint", sa.String(64)),
    ("openbao_unseal_confirmed_at", sa.DateTime()),
    ("openbao_unseal_confirmed_by", sa.String(255)),
)


def _columns(bind) -> set:
    if _TABLE not in set(inspect(bind).get_table_names()):
        return set()
    return {column["name"] for column in inspect(bind).get_columns(_TABLE)}


def upgrade() -> None:
    have = _columns(op.get_bind())
    if not have:
        return
    missing = [(name, kind) for name, kind in _COLUMNS if name not in have]
    if not missing:
        return
    with op.batch_alter_table(_TABLE) as batch:
        for name, kind in missing:
            batch.add_column(sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    have = _columns(op.get_bind())
    present = [name for name, _kind in _COLUMNS if name in have]
    if not present:
        return
    with op.batch_alter_table(_TABLE) as batch:
        for name in present:
            batch.drop_column(name)
