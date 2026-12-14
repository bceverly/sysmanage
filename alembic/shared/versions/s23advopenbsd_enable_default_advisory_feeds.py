# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Enable the default advisory feeds on existing installs (28.16 G20).

OpenBSD errata were off by default, against "security on by default": an
OpenBSD host whose feed never runs reads as fully patched.  The registry now
turns it on (``backend/advisory/advisory_sources.py``), and a new settings
row takes every default-on feed; an existing row recorded only the four feeds
of its day, so Fedora, Alpine, FreeBSD and OpenBSD are appended where missing.
No API has ever let an operator change this list, so there is no choice to
respect.  Nothing else in the list is touched.

Data-only (no schema change).  Idempotent; safe on SQLite + PostgreSQL.

Revision ID: s23advopenbsd
Revises: s22mirrorcat
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "s23advopenbsd"
down_revision: Union[str, None] = "s22mirrorcat"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "shared_advisory_refresh_settings"
_NEW_SOURCES = ("fedora", "alpine", "freebsd", "openbsd")

_settings = sa.table(
    _TABLE,
    sa.column("id"),  # untyped: bind back exactly what the driver returned
    sa.column("enabled_sources", sa.JSON()),
)


def upgrade() -> None:
    bind = op.get_bind()
    if _TABLE not in inspect(bind).get_table_names():
        return
    for row in bind.execute(sa.select(_settings.c.id, _settings.c.enabled_sources)):
        sources = list(row.enabled_sources or [])
        missing = [s for s in _NEW_SOURCES if s not in sources]
        if missing:
            bind.execute(
                _settings.update()
                .where(_settings.c.id == row.id)
                .values(enabled_sources=sources + missing)
            )


def downgrade() -> None:
    # Not reversed: the migration cannot tell its own additions from an
    # operator's later choice, and switching a security feed off silently is
    # the outcome this exists to prevent.
    pass
