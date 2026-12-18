# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""TLS for the OpenTelemetry export to Grafana (ROADMAP 28.4, decision of
2026-12-18).

* ``grafana_integration_settings.otlp_tls``: the collectors SysManage
  deploys send OTLP (port 4317) over TLS, verifying the receiver's
  certificate.  Default false, as before: a receiver that speaks plaintext
  would stop getting metrics the moment it turned on.
* ``grafana_integration_settings.otlp_ca_pem``: the CA certificate (PEM)
  that receiver's certificate chains to, written next to the collector's
  configuration; empty means the host's trusted CAs.

Additive.  Idempotent; identical on SQLite and PostgreSQL.

Revision ID: q159otlptls
Revises: q158rolekeychain
"""

from typing import Union

import sqlalchemy as sa
from sqlalchemy import inspect

from alembic import op

revision: str = "q159otlptls"
down_revision: Union[str, None] = "q158rolekeychain"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

TABLE = "grafana_integration_settings"


def _columns(bind) -> set:
    if TABLE not in set(inspect(bind).get_table_names()):
        return set()
    return {column["name"] for column in inspect(bind).get_columns(TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if TABLE not in set(inspect(bind).get_table_names()):
        return
    have = _columns(bind)
    with op.batch_alter_table(TABLE) as batch:
        if "otlp_tls" not in have:
            batch.add_column(
                sa.Column(
                    "otlp_tls",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                )
            )
        if "otlp_ca_pem" not in have:
            batch.add_column(sa.Column("otlp_ca_pem", sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    have = _columns(bind)
    if not have:
        return
    with op.batch_alter_table(TABLE) as batch:
        if "otlp_ca_pem" in have:
            batch.drop_column("otlp_ca_pem")
        if "otlp_tls" in have:
            batch.drop_column("otlp_tls")
