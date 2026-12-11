# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Mark an installation that already has users or hosts as one made before
post-quantum became the default (ROADMAP 28.18).

A fresh installation refuses classical key exchange and requires the
post-quantum agent channel from the start (backend/services/post_quantum.py).
An existing one keeps what it had: this writes
``server_configuration.settings["post_quantum_defaults"] = "existing"`` when
the database already holds a user or a host, and nothing on a new database
(migrations run before the first user exists).  Data only; idempotent and
identical on SQLite and PostgreSQL.

Revision ID: q140pqdefaults
Revises: q139verifyconcurrency
"""

import json
import uuid
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "q140pqdefaults"
down_revision: Union[str, None] = "q139verifyconcurrency"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

KEY = "post_quantum_defaults"
EXISTING = "existing"
# backend.persistence.models.server_configuration.SINGLETON_SERVER_CONFIG_ID
SINGLETON = uuid.UUID("00000000-0000-0000-0000-000000000004")


def _tables(bind):
    return set(sa.inspect(bind).get_table_names())


def _has_rows(bind, table: str) -> bool:
    ids = sa.table(table, sa.column("id"))
    return bind.execute(sa.select(ids.c.id).limit(1)).first() is not None


def _config_table(bind):
    id_type = (
        postgresql.UUID(as_uuid=True)
        if bind.dialect.name == "postgresql"
        else sa.String(36)
    )
    return sa.table(
        "server_configuration",
        sa.column("id", id_type),
        sa.column("air_gap_role", sa.String(40)),
        sa.column("federation_role", sa.String(40)),
        sa.column("settings", sa.JSON()),
    )


def _singleton_id(bind):
    return SINGLETON if bind.dialect.name == "postgresql" else str(SINGLETON)


def _as_dict(value) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return dict(value) if isinstance(value, dict) else {}


def upgrade() -> None:
    bind = op.get_bind()
    tables = _tables(bind)
    if "server_configuration" not in tables:
        return
    existing = any(_has_rows(bind, name) for name in ("user", "host") if name in tables)
    if not existing:
        return
    config = _config_table(bind)
    row = bind.execute(sa.select(config.c.id, config.c.settings)).first()
    if row is None:
        bind.execute(
            config.insert().values(
                id=_singleton_id(bind),
                air_gap_role="standard",
                federation_role="none",
                settings={KEY: EXISTING},
            )
        )
        return
    settings = _as_dict(row.settings)
    if settings.get(KEY) == EXISTING:
        return
    settings[KEY] = EXISTING
    bind.execute(config.update().where(config.c.id == row.id).values(settings=settings))


def downgrade() -> None:
    bind = op.get_bind()
    if "server_configuration" not in _tables(bind):
        return
    config = _config_table(bind)
    for row in bind.execute(sa.select(config.c.id, config.c.settings)).fetchall():
        settings = _as_dict(row.settings)
        if KEY in settings:
            settings.pop(KEY)
            bind.execute(
                config.update().where(config.c.id == row.id).values(settings=settings)
            )
