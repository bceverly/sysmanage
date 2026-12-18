# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q160scriptapproval: the automation engine's script-run approvals in the
database (ROADMAP 28.5); idempotent, and the downgrade drops the table."""

import os
import sqlite3
import tempfile

from tests.test_cve_shared_partition_migration import _alembic

TABLE = "script_run_approval"


def _tables(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        return {r[0] for r in rows}
    finally:
        conn.close()


def test_the_approval_table_comes_and_goes():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q159otlptls"], db_path)
        assert TABLE not in _tables(db_path)
        _alembic(["upgrade", "q160scriptapproval"], db_path)
        assert TABLE in _tables(db_path)
        _alembic(["upgrade", "q160scriptapproval"], db_path)  # idempotent
        _alembic(["downgrade", "q159otlptls"], db_path)
        assert TABLE not in _tables(db_path)
        _alembic(["upgrade", "q160scriptapproval"], db_path)
        assert TABLE in _tables(db_path)
    finally:
        os.unlink(db_path)
