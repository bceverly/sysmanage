# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Post-quantum snapshot signer and the rekey flow (ROADMAP 28.18, 2026-12-22)

Tenant data.  ``backup_target`` gains the snapshot signer's post-quantum key
(restate 5.4 dual signatures, ML-DSA-87 + Ed448): its public half (sent as
``trusted_pq_key`` to hosts whose restate checks both signatures), its id
and the OpenBAO reference of its secret half (released to the storage host
for one sign job at a time, never stored here).

``backup_policy`` gains the rekey flow's state (restate 5.5 ``rekey``): when
an operator asked for the repository to be moved onto its post-quantum key
(the storage host's grant then allows the rekey), when the repository was
read back with that key alone, and when the proxy's undo journal was
removed.

Additive. Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q172backuppqsign
Revises: q171fedreqnonce
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q172backuppqsign"
down_revision: Union[str, None] = "q171fedreqnonce"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TARGET_COLUMNS = (
    ("sign_pq_public_key", sa.Text()),
    ("sign_pq_fingerprint", sa.String(64)),
    ("sign_pq_key_ref", sa.String(512)),
)
_POLICY_COLUMNS = (
    ("rekey_requested_at", sa.DateTime()),
    ("rekey_checked_at", sa.DateTime()),
    ("rekey_undo_dropped_at", sa.DateTime()),
)


def _columns(table):
    insp = inspect(op.get_bind())
    if table not in set(insp.get_table_names()):
        return None
    return {c["name"] for c in insp.get_columns(table)}


def _add(table, wanted):
    present = _columns(table)
    if present is None:
        return
    for name, kind in wanted:
        if name not in present:
            op.add_column(table, sa.Column(name, kind, nullable=True))


def _drop(table, wanted):
    present = _columns(table)
    if present is None:
        return
    names = [name for name, _kind in wanted if name in present]
    if names:
        with op.batch_alter_table(table) as batch:
            for name in names:
                batch.drop_column(name)


def upgrade() -> None:
    _add("backup_target", _TARGET_COLUMNS)
    _add("backup_policy", _POLICY_COLUMNS)


def downgrade() -> None:
    _drop("backup_policy", _POLICY_COLUMNS)
    _drop("backup_target", _TARGET_COLUMNS)
