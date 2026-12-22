# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""message_queue.carries_secrets: scrub secret-bearing bodies (2026-12-22)

A lab proof found delivered ``apply_deployment_plan`` rows keeping the
rendered automation script, with a secret parameter's value in clear, for up
to seven days (and failed rows for good).  Ubuntu Pro tokens, new host user
passwords and the other commands built from secrets did the same.  A message
queued with a secret in its body is now flagged; once it reaches a final
status (completed, failed, expired) its body is replaced with a marker that
keeps only what status and audit need, and the flag is cleared
(``backend/websocket/queue_secrets.py``).

Rows already in the queue are flagged here by the same command types and
key names the queue uses, so the next maintenance pass scrubs the settled
ones; a row still waiting keeps its body until it settles.

Every database with a message queue (bootstrap and tenant).  Additive.
Idempotent; safe on SQLite + PostgreSQL.

Revision ID: q173mqsecrets
Revises: q172backuppqsign
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q173mqsecrets"
down_revision: Union[str, None] = "q172backuppqsign"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "message_queue"
_COLUMN = "carries_secrets"
_INDEX = "ix_message_queue_carries_secrets"

# A copy of queue_secrets.SECRET_COMMANDS and the commonest secret key names,
# as they appear in json.dumps output (a migration does not import the
# application's classifier: it must keep meaning what it meant today).
_PATTERNS = tuple(
    f'%"command_type": "{command}"%'
    for command in (
        "apply_deployment_plan",
        "ubuntu_pro_attach",
        "create_host_user",
        "create_child_host",
        "backup_configure",
        "backup_run",
        "backup_restore",
        "equip_backup",
        "cloud_backup_enable",
        "cloud_backup_run",
        "cloud_drive_run",
        "cloud_dav_run",
        "cloud_notes_export",
        "cloud_notes_run",
        "offsite_cloud_run",
        "deploy_files",
    )
) + tuple(
    f'%"{key}": "%'
    for key in (
        "token",
        "password",
        "secret",
        "secret_key",
        "private_key",
        "passphrase",
        "temp_root_password",
        "master_key",
    )
)


def _columns(bind) -> set:
    if _TABLE not in set(inspect(bind).get_table_names()):
        return set()
    return {column["name"] for column in inspect(bind).get_columns(_TABLE)}


def _indexes(bind) -> set:
    return {index["name"] for index in inspect(bind).get_indexes(_TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    have = _columns(bind)
    if not have:
        return
    if _COLUMN not in have:
        op.add_column(
            _TABLE,
            sa.Column(_COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if _INDEX not in _indexes(bind):
        op.create_index(_INDEX, _TABLE, [_COLUMN])
    table = sa.table(
        _TABLE,
        sa.column("direction", sa.String()),
        sa.column("message_data", sa.Text()),
        sa.column(_COLUMN, sa.Boolean()),
    )
    op.execute(
        table.update()
        .where(table.c.direction == "outbound")
        .where(sa.or_(*(table.c.message_data.like(p) for p in _PATTERNS)))
        .values({_COLUMN: sa.true()})
    )


def downgrade() -> None:
    bind = op.get_bind()
    if _COLUMN not in _columns(bind):
        return
    if _INDEX in _indexes(bind):
        op.drop_index(_INDEX, table_name=_TABLE)
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_column(_COLUMN)
