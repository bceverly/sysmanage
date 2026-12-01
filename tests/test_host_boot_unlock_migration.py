# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q125bootunlock: whether a reboot stops at a disk passphrase prompt --
added idempotently and removed by the downgrade (SQLite)."""

import os
import tempfile

from tests.test_backup_proxy_migration import _columns
from tests.test_backup_rules_migration import _alembic

_NEW = ("boot_unlock_required", "boot_unlock_method", "boot_unlock_checked_at")


def test_the_columns_come_and_go_idempotently():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "head"], db_path)
        assert set(_NEW) <= set(_columns(db_path, "host"))
        _alembic(["stamp", "q124updatefloor"], db_path)
        _alembic(["upgrade", "head"], db_path)  # already there: nothing to do
        _alembic(["downgrade", "q124updatefloor"], db_path)
        assert not set(_NEW) & set(_columns(db_path, "host"))
        _alembic(["upgrade", "head"], db_path)
        assert set(_NEW) <= set(_columns(db_path, "host"))
    finally:
        os.unlink(db_path)
