# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q180rekeyoffsite: backup_policy.rekey_offsite_full_at is added
idempotently and removed by a downgrade (SQLite)."""

import os
import tempfile

from tests.test_backup_rules_migration import _alembic
from tests.test_backup_signing_migration import _columns

COLUMN = "rekey_offsite_full_at"
BEFORE = "q179tenantkey"


def test_the_rekey_offsite_column_is_idempotent_and_reversible():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "head"], db_path)
        assert COLUMN in _columns(db_path, "backup_policy")
        _alembic(["stamp", BEFORE], db_path)
        _alembic(["upgrade", "head"], db_path)
        assert COLUMN in _columns(db_path, "backup_policy")
        _alembic(["downgrade", BEFORE], db_path)
        assert COLUMN not in _columns(db_path, "backup_policy")
        _alembic(["upgrade", "head"], db_path)
        assert COLUMN in _columns(db_path, "backup_policy")
    finally:
        os.unlink(db_path)
