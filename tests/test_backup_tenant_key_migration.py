# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q179tenantkey: a tenant's own backup keys (ROADMAP 28.5) -- the
backup_tenant_key table and backup_policy.tenant_keyed; idempotent, and the
downgrade removes both."""

import os
import sqlite3
import tempfile

from tests.test_cve_shared_partition_migration import _alembic


def _schema(db_path):
    conn = sqlite3.connect(db_path)
    try:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master")}
        columns = {row[1] for row in conn.execute("PRAGMA table_info(backup_policy)")}
        return "backup_tenant_key" in tables, "tenant_keyed" in columns
    finally:
        conn.close()


def test_the_tenant_key_schema_comes_and_goes():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q178qbodies"], db_path)
        assert _schema(db_path) == (False, False)
        _alembic(["upgrade", "q179tenantkey"], db_path)
        assert _schema(db_path) == (True, True)
        _alembic(["downgrade", "q178qbodies"], db_path)
        assert _schema(db_path) == (False, False)
        # Running the upgrade twice is harmless.
        _alembic(["upgrade", "q179tenantkey"], db_path)
        _alembic(["upgrade", "q179tenantkey"], db_path)
        assert _schema(db_path) == (True, True)
    finally:
        os.unlink(db_path)
