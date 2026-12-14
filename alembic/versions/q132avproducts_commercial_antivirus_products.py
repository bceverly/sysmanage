# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""commercial_antivirus_status: one row per product (2026-12-02).

A host can run more than one commercial product (Microsoft Defender in
passive mode beside CrowdStrike Falcon, say), and the agent now detects
CrowdStrike Falcon, SentinelOne, Sophos, Trellix / McAfee and Symantec
besides Defender.  The table already allowed several rows per host; these
columns say which product a row is and in what order the agent sent them:

``vendor`` (defender, crowdstrike, sentinelone, sophos, trellix, symantec;
NULL from an older agent), ``position`` (0 = the product protecting the host,
NOT NULL, 0 for every existing row), ``on_demand_scan`` (SysManage's malware
scans can run this product's own scanner on the host) and ``mode`` (normal,
passive, edr_block, reduced_functionality).  Existing Defender rows get
``vendor = 'defender'``.  Additive; idempotent; SQLite and PostgreSQL alike.

Revision ID: q132avproducts
Revises: q131avexclusion
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q132avproducts"
down_revision: Union[str, None] = "q131avexclusion"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

TABLE = "commercial_antivirus_status"
_COLUMNS = (
    ("vendor", lambda: sa.Column("vendor", sa.String(32), nullable=True)),
    (
        "position",
        lambda: sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
    ),
    (
        "on_demand_scan",
        lambda: sa.Column("on_demand_scan", sa.Boolean(), nullable=True),
    ),
    ("mode", lambda: sa.Column("mode", sa.String(32), nullable=True)),
)


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return
    have = {c["name"] for c in inspector.get_columns(TABLE)}
    for name, column in _COLUMNS:
        if name not in have:
            op.add_column(TABLE, column())
    op.execute(
        # nosemgrep: avoid-sqlalchemy-text -- Alembic migration: SQL built from this migration's own constants and schema names, no outside input
        sa.text(
            f"UPDATE {TABLE} SET vendor = 'defender' "  # nosec B608  # constant table
            "WHERE vendor IS NULL AND product_name LIKE 'Microsoft Defender%'"
        )
    )


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    if TABLE not in set(inspector.get_table_names()):
        return
    have = {c["name"] for c in inspector.get_columns(TABLE)}
    with op.batch_alter_table(TABLE) as batch:
        for name, _column in _COLUMNS:
            if name in have:
                batch.drop_column(name)
