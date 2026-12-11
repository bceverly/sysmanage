# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Who holds the database connections, and a retryable 503 when none is
free (backend/persistence/pool_watch.py; production 2026-12-05: a tenant pool
stayed full after a restart and four scans got a 500 that named nobody)."""

import itertools
import logging

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.pool import QueuePool

from backend.persistence import pool_watch
from backend.startup.exception_handlers import register_exception_handlers


@pytest.fixture(name="engine")
def _engine(tmp_path):
    pool_watch.install({"database_pool": {"hold_warning_seconds": 0.05}})
    pool_watch._warned.clear()
    engine = create_engine(
        f"sqlite:///{tmp_path / 'p.db'}", poolclass=QueuePool,
        pool_size=1, max_overflow=0, pool_timeout=0.2,
    )  # fmt: skip
    yield engine
    engine.dispose()
    pool_watch.install({})  # back to the default threshold


def hold_a_connection(engine):
    """The call site the watcher should name."""
    return engine.connect()


def test_the_holder_is_named_while_the_pool_is_full(engine):
    held = hold_a_connection(engine)
    try:
        with pytest.raises(PoolTimeoutError):
            engine.connect()
        rows = pool_watch.holders(engine.pool)
        assert len(rows) == 1
        # a test file is not SysManage code, so the site says so
        assert rows[0][1].startswith("(outside SysManage code)") and rows[0][0] >= 0
    finally:
        held.close()
    assert pool_watch.holders(engine.pool) == []


def test_a_slow_hold_is_logged_once_per_site(engine, caplog, monkeypatch):
    clock = itertools.count(100.0)  # each reading one second later
    monkeypatch.setattr(pool_watch, "_clock", lambda: next(clock))
    with caplog.at_level(logging.WARNING, logger="backend.persistence.pool_watch"):
        for _ in range(2):
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
    slow = [r for r in caplog.records if "was held for" in r.getMessage()]
    assert len(slow) == 1  # the same site again within ten minutes: quiet


def test_install_is_idempotent_and_a_zero_threshold_turns_the_warning_off():
    pool_watch.install({"database_pool": {"hold_warning_seconds": 0}})
    assert pool_watch._settings["hold_warning"] == float("inf")
    pool_watch.install({"database_pool": {"hold_warning_seconds": "junk"}})
    assert pool_watch._settings["hold_warning"] == 10.0
    pool_watch.install({})


def test_a_pool_timeout_is_a_retryable_503_not_a_500(caplog):
    app = FastAPI()
    register_exception_handlers(app, ["http://ui.example"])

    @app.get("/scan")
    def scan():
        raise PoolTimeoutError("QueuePool limit of size 5 overflow 10 reached")

    with caplog.at_level(logging.WARNING, logger="backend.persistence.pool_watch"):
        response = TestClient(app).get("/scan", headers={"Origin": "http://ui.example"})
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "5"
    assert response.json()["reason"] == "database_busy"
    assert response.headers["Access-Control-Allow-Origin"] == "http://ui.example"
    assert any("No database connection for GET /scan" in r.getMessage()
               for r in caplog.records)  # fmt: skip


def test_a_connection_held_on_purpose_is_neither_warned_about_nor_blamed(
    engine, caplog
):
    """The leadership advisory locks keep their connection for the process's
    life (the first load run logged them as 94 s holds)."""
    conn = engine.connect()
    pool_watch.long_lived(conn)
    assert pool_watch.holders(engine.pool) == []
    with caplog.at_level(logging.WARNING, logger="backend.persistence.pool_watch"):
        conn.close()
    assert not [r for r in caplog.records if "was held for" in r.getMessage()]
    pool_watch.long_lived(object())  # anything else: ignored


def test_taking_the_last_connection_lists_the_holders(engine, caplog):
    """Before anyone waits out the timeout, a full pool says who holds it."""
    with caplog.at_level(logging.WARNING, logger="backend.persistence.pool_watch"):
        conn = engine.connect()
        conn.close()
    full = [r.getMessage() for r in caplog.records if "is in use" in r.getMessage()]
    assert len(full) == 1 and "(1); held by:" in full[0]
