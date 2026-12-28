# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q184keyhost: a tenant's key host (ROADMAP 28.5) -- the backup_key_host
table and backup_policy.tenant_switch_at; idempotent, and the downgrade
removes both."""

import os
import sqlite3
import tempfile

from tests.test_cve_shared_partition_migration import _alembic


def _schema(db_path):
    conn = sqlite3.connect(db_path)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        columns = {row[1] for row in conn.execute("PRAGMA table_info(backup_policy)")}
        return "backup_key_host" in tables, "tenant_switch_at" in columns
    finally:
        conn.close()


def test_the_key_host_schema_comes_and_goes():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q183malwaredefault"], db_path)
        assert _schema(db_path) == (False, False)
        _alembic(["upgrade", "q184keyhost"], db_path)
        assert _schema(db_path) == (True, True)
        _alembic(["downgrade", "q183malwaredefault"], db_path)
        assert _schema(db_path) == (False, False)
        # Running the upgrade twice is harmless.
        _alembic(["upgrade", "q184keyhost"], db_path)
        _alembic(["upgrade", "q184keyhost"], db_path)
        assert _schema(db_path) == (True, True)
    finally:
        os.unlink(db_path)
