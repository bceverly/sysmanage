# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q181replicarewrap: backup_replica's rewrap columns are added
idempotently and removed by a downgrade (SQLite)."""

import os
import tempfile

from tests.test_backup_rules_migration import _alembic
from tests.test_backup_signing_migration import _columns

COLUMNS = {"rewrap_requested_at", "rewrap_done", "rewrap_staged", "rewrap_checked_at"}
BEFORE = "q180rekeyoffsite"


def test_the_replica_rewrap_columns_are_idempotent_and_reversible():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "head"], db_path)
        assert COLUMNS <= set(_columns(db_path, "backup_replica"))
        _alembic(["stamp", BEFORE], db_path)
        _alembic(["upgrade", "head"], db_path)
        assert COLUMNS <= set(_columns(db_path, "backup_replica"))
        _alembic(["downgrade", BEFORE], db_path)
        assert not COLUMNS & set(_columns(db_path, "backup_replica"))
        _alembic(["upgrade", "head"], db_path)
        assert COLUMNS <= set(_columns(db_path, "backup_replica"))
    finally:
        os.unlink(db_path)
