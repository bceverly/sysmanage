# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The rate hold of four-eyes is atomic per sender (ROADMAP 28.5, Bryan's
decision of 2026-12-18 on the decision-24 audit).

The hold reads the sender's count and then writes the ledger; two requests
from one person at the same moment both read before either wrote, and both
went ahead.  The sender's lock (``fleet_rate_lock``) now spans the read and
the write until the transaction ends.  These race several requests from one
sender, each on its own thread and session, with a threshold of 3: exactly
three go ahead.  On SQLite always; on PostgreSQL (the advisory lock every
worker shares) when ``DATABASE_URL`` points at a server, as in CI."""

# pylint: disable=redefined-outer-name,unused-argument,import-outside-toplevel

import os
import threading
import time
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.persistence.db import Base
from backend.persistence.models import FleetCommandLedger
from backend.services import backup_four_eyes as four_eyes
from backend.services import fleet_four_eyes, fleet_rate_hold, fleet_rate_lock

THRESHOLD = 3
SENDERS = 6
REBOOT = {"data": {"command_type": "reboot_system"}}
_DB_URL = os.environ.get("DATABASE_URL", "")
_PG_SCRATCH = "sysmanage_ratelock"


@contextmanager
def _four_eyes_on():
    """Four-eyes on with a threshold of 3 and a 10-minute window."""
    with patch.object(four_eyes, "engine", object), patch.object(
        fleet_four_eyes, "enabled", lambda: True
    ), patch.object(
        fleet_four_eyes, "needs_approval", lambda _eng, hosts: hosts > THRESHOLD
    ), patch.object(
        fleet_four_eyes, "window_minutes", lambda: 10
    ):
        yield


def _ctx(principal="user:alice@example.com"):
    ctx = fleet_rate_hold.RequestContext(
        method="POST", path="/x", query="", body=b"{}", authorization="Bearer t"
    )
    ctx.principal = principal
    return ctx


def _ledger_engine(url, **kwargs):
    engine = create_engine(url, **kwargs)
    Base.metadata.create_all(engine, tables=[FleetCommandLedger.__table__])
    return engine


@pytest.fixture
def sqlite_engine(tmp_path):
    engine = _ledger_engine(
        f"sqlite:///{tmp_path / 'ledger.db'}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    yield engine
    engine.dispose()


def _send(engine, barrier, outcome, host, before_commit=False, pause=0.2):
    """One request from alice: count one host, wait, then commit."""
    token = fleet_rate_hold.bind(_ctx())
    session = sessionmaker(bind=engine)()
    try:
        barrier.wait()
        if before_commit:
            fleet_rate_hold.hold_before_commit(session, [host])
        else:
            fleet_rate_hold.on_command(session, host, "command", REBOOT)
        time.sleep(pause)  # the route's own work before its commit
        session.commit()
        outcome.append("sent")
    except fleet_rate_hold.RateHeld:
        session.rollback()
        outcome.append("held")
    finally:
        session.close()
        fleet_rate_hold.unbind(token)


def _race(engine, before_commit=False):
    barrier = threading.Barrier(SENDERS)
    outcome = []
    threads = [
        threading.Thread(
            target=_send,
            args=(engine, barrier, outcome, str(uuid.uuid4()), before_commit),
        )
        for _ in range(SENDERS)
    ]
    with _four_eyes_on():
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
    with sessionmaker(bind=engine)() as session:
        rows = session.query(FleetCommandLedger.host_id).distinct().count()
    return outcome, rows


@pytest.mark.parametrize("before_commit", [False, True])
def test_only_the_allowed_number_go_ahead_at_once_on_sqlite(
    sqlite_engine, before_commit
):
    outcome, rows = _race(sqlite_engine, before_commit)
    assert sorted(outcome) == ["held"] * 3 + ["sent"] * 3
    assert rows == THRESHOLD


def test_without_the_lock_the_race_lets_them_all_through(sqlite_engine):
    """The race these tests close is real: with the lock taken out (the
    code before the fix), every request reads the count before any commits."""
    with patch.object(fleet_rate_lock, "take", lambda *_a, **_k: True):
        outcome, rows = _race(sqlite_engine)
    assert outcome.count("sent") > THRESHOLD
    assert rows > THRESHOLD


def test_the_lock_is_held_until_the_transaction_ends(sqlite_engine):
    ctx = _ctx()
    session = sessionmaker(bind=sqlite_engine)()
    with _four_eyes_on():
        token = fleet_rate_hold.bind(ctx)
        try:
            fleet_rate_hold.on_command(session, "h1", "command", REBOOT)
            held_by = fleet_rate_lock.holder(None, ctx.principal)
            assert held_by is session.get_transaction()
            session.flush()  # writing is not the end of it
            assert fleet_rate_lock.holder(None, ctx.principal) is held_by
            session.rollback()
            assert fleet_rate_lock.holder(None, ctx.principal) is None
        finally:
            fleet_rate_hold.unbind(token)
            session.close()


def test_one_request_does_not_wait_on_itself(sqlite_engine):
    """An enqueue that opens its own session inside a request whose route
    session holds the lock goes ahead at once (no self-deadlock)."""
    ctx = _ctx()
    route, own = (sessionmaker(bind=sqlite_engine)() for _ in range(2))
    with _four_eyes_on(), patch.object(fleet_rate_lock, "WAIT_SECONDS", 0.1):
        token = fleet_rate_hold.bind(ctx)
        try:
            fleet_rate_hold.hold_before_commit(route, ["h1"])
            fleet_rate_hold.on_command(own, "h2", "command", REBOOT)
            own.commit()
            route.commit()
        finally:
            fleet_rate_hold.unbind(token)
            route.close()
            own.close()


def test_a_sender_whose_lock_is_busy_is_held_not_let_through(sqlite_engine):
    other = sessionmaker(bind=sqlite_engine)()
    mine = sessionmaker(bind=sqlite_engine)()
    with _four_eyes_on(), patch.object(fleet_rate_lock, "WAIT_SECONDS", 0.1):
        first = fleet_rate_hold.bind(_ctx())
        try:
            fleet_rate_hold.on_command(other, "h1", "command", REBOOT)
        finally:
            fleet_rate_hold.unbind(first)
        second = fleet_rate_hold.bind(_ctx())
        try:
            with pytest.raises(fleet_rate_hold.RateHeld):
                fleet_rate_hold.on_command(mine, "h2", "command", REBOOT)
        finally:
            fleet_rate_hold.unbind(second)
            other.close()
            mine.close()


def test_other_senders_do_not_wait(sqlite_engine):
    alice = sessionmaker(bind=sqlite_engine)()
    bob = sessionmaker(bind=sqlite_engine)()
    with _four_eyes_on(), patch.object(fleet_rate_lock, "WAIT_SECONDS", 0.1):
        first = fleet_rate_hold.bind(_ctx("user:alice@example.com"))
        try:
            fleet_rate_hold.on_command(alice, "h1", "command", REBOOT)
        finally:
            fleet_rate_hold.unbind(first)
        second = fleet_rate_hold.bind(_ctx("user:bob@example.com"))
        try:
            fleet_rate_hold.on_command(bob, "h2", "command", REBOOT)
        finally:
            fleet_rate_hold.unbind(second)
            alice.close()
            bob.close()


def test_a_mock_session_is_not_locked():
    assert fleet_rate_lock.take(object(), _ctx(), "user:alice") is False


# --- PostgreSQL: the advisory lock every worker shares -----------------------


def _pg_admin(url):
    import psycopg

    base = url.rpartition("/")[0].replace("postgresql+psycopg://", "postgresql://")
    conn = psycopg.connect(f"{base}/postgres", autocommit=True)
    return conn


@pytest.fixture
def pg_engine():
    if not _DB_URL.startswith(("postgresql://", "postgres://", "postgresql+")):
        pytest.skip("set DATABASE_URL to a PostgreSQL server to race on it")
    pytest.importorskip("psycopg")
    base = _DB_URL.rpartition("/")[0]
    driver = base.replace("postgresql://", "postgresql+psycopg://", 1).replace(
        "postgres://", "postgresql+psycopg://", 1
    )
    with _pg_admin(_DB_URL) as admin:
        # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query  # test fixture: DDL cannot be parameterized; _PG_SCRATCH is an internal constant
        admin.execute(f'DROP DATABASE IF EXISTS "{_PG_SCRATCH}"')
        # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query  # test fixture: DDL cannot be parameterized; _PG_SCRATCH is an internal constant
        admin.execute(f'CREATE DATABASE "{_PG_SCRATCH}"')
    engine = _ledger_engine(f"{driver}/{_PG_SCRATCH}", pool_size=SENDERS + 2)
    yield engine
    engine.dispose()
    with _pg_admin(_DB_URL) as admin:
        # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query  # test fixture: DDL cannot be parameterized; _PG_SCRATCH is an internal constant
        admin.execute(f'DROP DATABASE IF EXISTS "{_PG_SCRATCH}"')


@pytest.mark.parametrize("before_commit", [False, True])
def test_only_the_allowed_number_go_ahead_at_once_on_postgresql(
    pg_engine, before_commit
):
    outcome, rows = _race(pg_engine, before_commit)
    assert sorted(outcome) == ["held"] * 3 + ["sent"] * 3
    assert rows == THRESHOLD


def test_without_the_lock_postgresql_lets_them_all_through(pg_engine):
    with patch.object(fleet_rate_lock, "take", lambda *_a, **_k: True):
        outcome, rows = _race(pg_engine)
    assert outcome.count("sent") > THRESHOLD
    assert rows > THRESHOLD
