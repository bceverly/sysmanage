# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backup verification on by default: every policy never given a cadence
is verified monthly (production, 2026-12-05).

Verification was off unless someone set it, so the hosts added to
production on 2026-11-30 (t14, t480, netbsd, macbookair, x13s) were never
verified and read "unproven" for good.  New policies now get 30 days with
the Pro+ engine, and a policy turned off keeps 0 (stored from now on, so it
is never mistaken for "never set").  This turns on the ones left unset.
The SysManage server's own policy is left alone: it is encrypted to the
break-glass escrow key, whose secret the server never holds.  Without the
Pro+ engine nothing is queued, so a Community installation is unchanged.

Data only.  Idempotent: a second run finds no unset policy; safe on SQLite
and PostgreSQL.  The downgrade leaves the cadences as they are: it cannot
tell the ones this set from the ones an operator chose.

Revision ID: q135verifyon
Revises: q134repousage
"""

from typing import Union

import sqlalchemy as sa

from alembic import op

revision: str = "q135verifyon"
down_revision: Union[str, None] = "q134repousage"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

DEFAULT_VERIFY_DAYS = 30


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "backup_policy" not in set(inspector.get_table_names()):
        return  # the bootstrap database: no tenant tables
    columns = {c["name"] for c in inspector.get_columns("backup_policy")}
    if not {"verify_interval_days", "server_preset"} <= columns:
        return
    bind.execute(
        sa.text(
            "UPDATE backup_policy SET verify_interval_days = :days "
            "WHERE verify_interval_days IS NULL "
            "AND (server_preset IS NULL OR server_preset = :no)"
        ),
        {"days": DEFAULT_VERIFY_DAYS, "no": False},
    )


def downgrade() -> None:
    """Nothing to undo safely (see the module docstring)."""
