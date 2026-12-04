# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q133restatever: host's restate and restate-proxy version columns are
added idempotently, existing hosts keep NULL (not reported yet), and a
downgrade removes them (SQLite)."""

import os
import sqlite3
import tempfile

from tests.test_backup_rules_migration import _alembic

COLUMNS = {"restate_version", "restate_proxy_version"}


def _sql(db_path, statement):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(statement).fetchall()
        conn.commit()
    finally:
        conn.close()
    return rows


def _columns(db_path):
    return {row[1] for row in _sql(db_path, "PRAGMA table_info(host)")}


def test_the_version_columns_are_added_idempotently_and_reversibly():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q132avproducts"], db_path)
        assert not COLUMNS & _columns(db_path)
        _sql(db_path, "INSERT INTO host (id, fqdn, active, approval_status) "
             "VALUES ('h1', 'h1.example', 1, 'approved')")  # fmt: skip
        _alembic(["upgrade", "head"], db_path)
        assert COLUMNS <= _columns(db_path)
        assert _sql(db_path, "SELECT restate_version, restate_proxy_version "
                    "FROM host") == [(None, None)]  # fmt: skip
        _alembic(["stamp", "q132avproducts"], db_path)
        _alembic(["upgrade", "head"], db_path)  # already there: no error
        _alembic(["downgrade", "q132avproducts"], db_path)
        assert not COLUMNS & _columns(db_path)
        assert _sql(db_path, "SELECT fqdn FROM host") == [("h1.example",)]
    finally:
        os.unlink(db_path)
