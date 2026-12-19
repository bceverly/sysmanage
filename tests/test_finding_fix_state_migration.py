# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q161fixonreboot: a vulnerability finding's fix_state ("on_reboot": the fix
is installed, active after a restart) and fix_installed; additive,
idempotent, and the downgrade drops them (2026-12-18)."""

import os
import tempfile

import sqlalchemy as sa

from tests.test_cve_shared_partition_migration import _alembic

TABLE = "host_vulnerability_finding"


def _columns(db_path):
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        return {column["name"] for column in sa.inspect(engine).get_columns(TABLE)}
    finally:
        engine.dispose()


def test_the_fix_state_columns_come_and_go():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q160scriptapproval"], db_path)
        assert "fix_state" not in _columns(db_path)
        _alembic(["upgrade", "q161fixonreboot"], db_path)
        assert {"fix_state", "fix_installed"} <= _columns(db_path)
        _alembic(["upgrade", "q161fixonreboot"], db_path)  # idempotent
        _alembic(["downgrade", "q160scriptapproval"], db_path)
        assert not {"fix_state", "fix_installed"} & _columns(db_path)
        _alembic(["upgrade", "q161fixonreboot"], db_path)
        assert {"fix_state", "fix_installed"} <= _columns(db_path)
    finally:
        os.unlink(db_path)
