# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q156fleetrate: the per-host command ledger and the approved schedules
(ROADMAP 28.5); idempotent, and the downgrade drops both."""

import os
import sqlite3
import tempfile

from tests.test_cve_shared_partition_migration import _alembic


def _tables(db_path):
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        return {r[0] for r in rows}
    finally:
        conn.close()


def test_the_ledger_and_the_approvals_come_and_go():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    wanted = {"fleet_command_ledger", "fleet_schedule_approval"}
    try:
        _alembic(["upgrade", "q155sessionchain"], db_path)
        assert not wanted & _tables(db_path)
        _alembic(["upgrade", "q156fleetrate"], db_path)
        assert wanted <= _tables(db_path)
        _alembic(["upgrade", "q156fleetrate"], db_path)  # idempotent
        _alembic(["downgrade", "q155sessionchain"], db_path)
        assert not wanted & _tables(db_path)
        _alembic(["upgrade", "q156fleetrate"], db_path)
        assert wanted <= _tables(db_path)
    finally:
        os.unlink(db_path)
