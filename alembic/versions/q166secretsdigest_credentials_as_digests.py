# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Credentials the server only compares, kept as digests; notification
channel settings encrypted (ROADMAP 28.5).

* ``host.host_token`` (the agent's credential), ``registration_keys.key`` and
  ``host_child.auto_approve_token`` held the value in clear, so a copy of the
  database let anyone act as every host or enroll machines.  Each becomes
  ``sha256$<hex>`` of the value (backend/security/secret_digest.py).  The
  server matches both shapes, so rows this has not reached still work.
  ``host_child.auto_approve_token`` widens from 36 to 128 characters first.
* ``notification_channel.config`` (webhook URLs and headers that carry
  tokens) is encrypted as one value (backend/security/at_rest.py
  EncryptedJSON); without a key in the configuration the rows stay as they
  are and are encrypted on their next write.

Idempotent (values already converted are skipped, the column is widened only
when narrower) and identical on SQLite and PostgreSQL.  The downgrade leaves
the data converted: a digest cannot be turned back, and agents keep the
tokens they hold.

Revision ID: q166secretsdigest
Revises: q165childproof
"""

import hashlib
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "q166secretsdigest"
down_revision: Union[str, None] = "q165childproof"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PREFIX = "sha256$"
_DIGESTED = (
    ("host", "host_token"),
    ("registration_keys", "key"),
    ("host_child", "auto_approve_token"),
)
_WIDE = 128


def _columns(bind, table):
    inspector = sa.inspect(bind)
    if table not in inspector.get_table_names():
        return {}
    return {column["name"]: column for column in inspector.get_columns(table)}


def _widen_child_token(bind) -> None:
    column = _columns(bind, "host_child").get("auto_approve_token")
    if column is None:
        return
    length = getattr(column["type"], "length", None)
    if length is not None and length < _WIDE:
        with op.batch_alter_table("host_child") as batch:
            batch.alter_column(
                "auto_approve_token",
                existing_type=sa.String(length),
                type_=sa.String(_WIDE),
                existing_nullable=True,
            )


def _digest_column(bind, name, column) -> None:
    if column not in _columns(bind, name):
        return
    table = sa.table(name, sa.column("id"), sa.column(column))
    rows = bind.execute(
        sa.select(table.c.id, table.c[column]).where(table.c[column].isnot(None))
    ).fetchall()
    for row in rows:
        value = row[1]
        if not value or str(value).startswith(_PREFIX):
            continue
        stored = _PREFIX + hashlib.sha256(str(value).encode("utf-8")).hexdigest()
        bind.execute(
            table.update().where(table.c.id == row.id).values({column: stored})
        )


def _security_config():
    try:
        from backend.config import config  # pylint: disable=import-outside-toplevel

        return config.get_config().get("security", {})
    except Exception:  # pylint: disable=broad-exception-caught
        return {}


def _encrypt_channels(bind) -> None:
    if "config" not in _columns(bind, "notification_channel"):
        return
    from backend.security import at_rest  # pylint: disable=import-outside-toplevel

    security = _security_config()
    if not (security.get("at_rest_encryption_key") or security.get("jwt_secret")):
        print(
            "q166secretsdigest: no jwt_secret in the configuration; notification "
            "channel settings stay as they are until their next write"
        )
        return
    table = sa.table(
        "notification_channel", sa.column("id"), sa.column("config", sa.JSON())
    )
    for row in bind.execute(sa.select(table.c.id, table.c.config)).fetchall():
        value = row[1]
        if value is None or at_rest.is_encrypted_json(value):
            continue
        bind.execute(
            table.update()
            .where(table.c.id == row.id)
            .values(config=at_rest.encrypt_json(value, security))
        )


def upgrade() -> None:
    bind = op.get_bind()
    _widen_child_token(bind)
    for name, column in _DIGESTED:
        _digest_column(bind, name, column)
    _encrypt_channels(bind)


def downgrade() -> None:
    """Nothing to undo: a digest cannot be turned back into its value."""
