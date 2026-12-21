# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q163avengine: commercial_antivirus_status.engine_version is added
idempotently and the downgrade drops it (SQLite, 2026-12-20)."""

import os
import tempfile

import sqlalchemy as sa

from tests.test_cve_shared_partition_migration import _alembic

TABLE = "commercial_antivirus_status"


def _columns(db_path):
    engine = sa.create_engine(f"sqlite:///{db_path}")
    try:
        return {column["name"] for column in sa.inspect(engine).get_columns(TABLE)}
    finally:
        engine.dispose()


def test_the_engine_version_column_comes_and_goes():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        _alembic(["upgrade", "q162vendorstatus"], db_path)
        assert "engine_version" not in _columns(db_path)
        _alembic(["upgrade", "q163avengine"], db_path)
        assert "engine_version" in _columns(db_path)
        _alembic(["stamp", "q162vendorstatus"], db_path)
        _alembic(["upgrade", "q163avengine"], db_path)  # already there: no error
        _alembic(["downgrade", "q162vendorstatus"], db_path)
        assert "engine_version" not in _columns(db_path)
        _alembic(["downgrade", "q162vendorstatus"], db_path)  # nothing to drop
    finally:
        os.unlink(db_path)
