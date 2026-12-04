# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""s21cveauto: the CVE refresh interval becomes automatic, except where an
operator already picked one (production's 1 hour, 2026-12-04)."""

import os
import sqlite3
import tempfile
from contextlib import closing

from tests.test_cve_shared_partition_migration import _alembic


def _rows(db_path):
    # closing(): a sqlite3 connection's own ``with`` commits but never closes,
    # and Python 3.14 fails the next test on the unclosed-database warning.
    with closing(sqlite3.connect(db_path)) as conn:
        return conn.execute(
            "SELECT refresh_interval_hours, interval_automatic "
            "FROM shared_cve_refresh_settings ORDER BY refresh_interval_hours"
        ).fetchall()


def test_a_picked_interval_stays_picked_and_the_default_becomes_automatic():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["--name", "shared", "upgrade", "s20advfrom"], db_path)
        with closing(sqlite3.connect(db_path)) as conn:
            for hours in (1, 24):
                conn.execute(
                    "INSERT INTO shared_cve_refresh_settings (id, enabled, "
                    "refresh_interval_hours, enabled_sources, created_at, updated_at) "
                    "VALUES (?, 1, ?, '[]', '2026-12-04', '2026-12-04')",
                    (f"row-{hours}", hours),
                )
            conn.commit()
        _alembic(["--name", "shared", "upgrade", "head"], db_path)
        assert _rows(db_path) == [(1, 0), (24, 1)]
        _alembic(["--name", "shared", "upgrade", "head"], db_path)  # idempotent
        _alembic(["--name", "shared", "downgrade", "s20advfrom"], db_path)
        with closing(sqlite3.connect(db_path)) as conn:
            columns = [
                r[1]
                for r in conn.execute("PRAGMA table_info(shared_cve_refresh_settings)")
            ]
        assert "interval_automatic" not in columns
    finally:
        os.unlink(db_path)
