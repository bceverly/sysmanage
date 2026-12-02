# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q132avproducts: commercial_antivirus_status's product columns are added
idempotently, existing rows get position 0 (and Defender's its vendor), and
a downgrade removes them (SQLite)."""

import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic

COLUMNS = {"vendor", "position", "on_demand_scan", "mode"}


def _columns(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("PRAGMA table_info(commercial_antivirus_status)").fetchall()
    finally:
        conn.close()
    return {row[1] for row in rows}


def _sql(db_path, statement):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(statement).fetchall()
        conn.commit()
    finally:
        conn.close()
    return rows


def test_the_product_columns_are_added_idempotently_and_reversibly():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q131avexclusion"], db_path)
        assert not COLUMNS & _columns(db_path)
        _sql(db_path, "INSERT INTO host (id, fqdn, active, approval_status) "
             "VALUES ('h1', 'h1.example', 1, 'approved')")  # fmt: skip
        for row_id, name in (("r1", "Microsoft Defender"), ("r2", "Norton")):
            _sql(db_path, "INSERT INTO commercial_antivirus_status (id, host_id, "
                 "product_name, created_at, last_updated) VALUES "
                 f"('{row_id}', 'h1', '{name}', '2026-12-01', '2026-12-01')")  # fmt: skip
        _alembic(["upgrade", "head"], db_path)
        assert COLUMNS <= _columns(db_path)
        rows = dict(_sql(db_path, "SELECT product_name, vendor || ':' || position "
                         "FROM commercial_antivirus_status"))  # fmt: skip
        assert rows["Microsoft Defender"] == "defender:0"
        assert _sql(db_path, "SELECT vendor, position FROM commercial_antivirus_status "
                    "WHERE id = 'r2'") == [(None, 0)]  # fmt: skip
        _alembic(["stamp", "q131avexclusion"], db_path)
        _alembic(["upgrade", "head"], db_path)  # already there: no error
        assert COLUMNS <= _columns(db_path)
        _alembic(["downgrade", "q131avexclusion"], db_path)
        assert not COLUMNS & _columns(db_path)
        _alembic(["upgrade", "head"], db_path)
        assert COLUMNS <= _columns(db_path)
    finally:
        os.unlink(db_path)
