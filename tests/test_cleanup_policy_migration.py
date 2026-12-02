# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q127cleanuppolicy: fleet cleanup policies, their rollouts and the run
columns (rollout, sizes, cache) -- added idempotently, removed by the
downgrade (SQLite)."""

import os
import tempfile

from tests.test_backup_offsite_migration import _tables
from tests.test_backup_proxy_migration import _columns
from tests.test_backup_rules_migration import _alembic

_RUN_COLUMNS = {"rollout_id", "rollout_stage", "reclaimable_bytes", "cache_bytes",
                "cache_status"}  # fmt: skip


def test_the_cleanup_policy_tables_and_run_columns_come_and_go():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "head"], db_path)
        assert {"package_cleanup_policy", "package_cleanup_rollout"} <= _tables(db_path)
        assert _RUN_COLUMNS <= set(_columns(db_path, "package_cleanup_run"))
        assert {"keep_kernels", "never_remove", "clean_caches"} <= set(
            _columns(db_path, "package_cleanup_policy")
        )
        _alembic(["stamp", "q126recovery"], db_path)
        _alembic(["upgrade", "head"], db_path)  # a rerun changes nothing
        _alembic(["downgrade", "q126recovery"], db_path)
        assert "package_cleanup_policy" not in _tables(db_path)
        assert not _RUN_COLUMNS & set(_columns(db_path, "package_cleanup_run"))
        assert "package_cleanup_run" in _tables(db_path)
        _alembic(["upgrade", "head"], db_path)
        assert "package_cleanup_rollout" in _tables(db_path)
    finally:
        os.unlink(db_path)
