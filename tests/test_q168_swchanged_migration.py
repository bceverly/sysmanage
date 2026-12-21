# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""q168swchanged: host.software_changed_at appears, nullable and empty; a
re-run changes nothing; a downgrade removes it; a database without the host
table is left alone."""

# pylint: disable=redefined-outer-name

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from alembic.migration import MigrationContext
from alembic.operations import Operations

_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "q168swchanged_host_software_changed_at.py"
)


def _migration():
    spec = importlib.util.spec_from_file_location("q168swchanged", _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(engine, step):
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            getattr(_migration(), step)()


def _columns(engine):
    return {c["name"] for c in sa.inspect(engine).get_columns("host")}


@pytest.fixture
def engine():
    eng = sa.create_engine("sqlite://", poolclass=StaticPool)
    with eng.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE host (id VARCHAR(36) PRIMARY KEY,"
                " software_updated_at DATETIME)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO host (id, software_updated_at) VALUES ('h1', '2026-12-21 10:00:00')"
            )
        )
    yield eng
    eng.dispose()


def test_upgrade_adds_an_empty_column(engine):
    _run(engine, "upgrade")
    assert "software_changed_at" in _columns(engine)
    with engine.connect() as conn:
        row = conn.execute(sa.text("SELECT software_changed_at FROM host")).one()
    assert row[0] is None  # no backfill: no rescan storm on upgrade


def test_upgrade_twice_is_harmless(engine):
    _run(engine, "upgrade")
    _run(engine, "upgrade")
    assert "software_changed_at" in _columns(engine)


def test_downgrade_removes_it(engine):
    _run(engine, "upgrade")
    _run(engine, "downgrade")
    _run(engine, "downgrade")
    assert "software_changed_at" not in _columns(engine)
    assert "software_updated_at" in _columns(engine)


def test_no_host_table_is_left_alone():
    eng = sa.create_engine("sqlite://", poolclass=StaticPool)
    try:
        _run(eng, "upgrade")
        _run(eng, "downgrade")
        assert "host" not in sa.inspect(eng).get_table_names()
    finally:
        eng.dispose()
