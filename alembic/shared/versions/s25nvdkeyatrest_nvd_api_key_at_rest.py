# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The NVD API key encrypted at rest (ROADMAP 28.5).

``shared_cve_refresh_settings.nvd_api_key`` held the key in clear.  The server
sends it, so it is encrypted (backend/security/at_rest.py), not hashed.  The
key comes from the server's configuration; without one the row is left as it
is, still readable, and is encrypted on its next write.

Data-only.  Idempotent (encrypted values are skipped); SQLite + PostgreSQL.
The downgrade leaves it encrypted.

Revision ID: s25nvdkeyatrest
Revises: s24vulnfeeds
"""

from typing import Union

import sqlalchemy as sa

from alembic import op

revision: str = "s25nvdkeyatrest"
down_revision: Union[str, None] = "s24vulnfeeds"
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "shared_cve_refresh_settings"


def _security_config():
    try:
        from backend.config import config  # pylint: disable=import-outside-toplevel

        return config.get_config().get("security", {})
    except Exception:  # pylint: disable=broad-exception-caught
        return {}


def upgrade() -> None:
    from backend.security import at_rest  # pylint: disable=import-outside-toplevel

    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if _TABLE not in inspector.get_table_names():
        return
    if "nvd_api_key" not in {c["name"] for c in inspector.get_columns(_TABLE)}:
        return
    security = _security_config()
    if not (security.get("at_rest_encryption_key") or security.get("jwt_secret")):
        print(
            "s25nvdkeyatrest: no jwt_secret; the NVD key is encrypted on its next write"
        )
        return
    table = sa.table(_TABLE, sa.column("id"), sa.column("nvd_api_key"))
    for row in bind.execute(sa.select(table.c.id, table.c.nvd_api_key)).fetchall():
        if row.nvd_api_key is None or at_rest.is_encrypted(row.nvd_api_key):
            continue
        bind.execute(
            table.update()
            .where(table.c.id == row.id)
            .values(nvd_api_key=at_rest.encrypt(row.nvd_api_key, security))
        )


def downgrade() -> None:
    """Nothing to undo."""
