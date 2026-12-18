# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Script-run approvals of the automation engine kept in the database
(ROADMAP 28.5, Bryan's decision 2026-12-18).

Each "worker" here is its own SQLAlchemy engine (its own connection pool) on
one database file, as two uvicorn workers are: an approval kept by one is
seen and decided by the other, two approvers deciding at once leave exactly
one decision, a pending approval past its time expires, and a "restart" (a
fresh engine) finds what was pending.  On SQLite always; on PostgreSQL (the
row lock) when ``DATABASE_URL`` points at a server, as in CI."""

# pylint: disable=redefined-outer-name,import-outside-toplevel

import os
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine

from backend.api import proplus_services
from backend.persistence.db import Base
from backend.persistence.models import ScriptRunApproval
from backend.services import script_run_approvals as store

_DB_URL = os.environ.get("DATABASE_URL", "")
_PG_SCRATCH = "sysmanage_scriptapproval"
APPROVERS = 6


class Refused(Exception):
    """What the engine's check raises (AutomationError there)."""


def _iso(delta=timedelta()):
    return (datetime.now(timezone.utc).replace(microsecond=0) + delta).isoformat()


def _record(**overrides):
    record = {
        "id": str(uuid.uuid4()),
        "execution_id": str(uuid.uuid4()),
        "script_id": "s1",
        "script_name": "restart nginx",
        "script_version": 2,
        "requested_by": "alice",
        "requesters": ["alice"],
        "requested_at": _iso(),
        "expires_at": _iso(timedelta(hours=24)),
        "host_ids": ["h1", "h2"],
        "parameter_values": {"unit": "nginx"},
        "rendered_content": "systemctl restart nginx",
        "shell": "bash",
        "timeout_seconds": 60,
        "status": "pending",
    }
    record.update(overrides)
    return record


def _pending(record):
    if record["status"] != "pending":
        raise Refused(record["status"])


def _engine(url, **kwargs):
    engine = create_engine(url, **kwargs)
    Base.metadata.create_all(engine, tables=[ScriptRunApproval.__table__])
    return engine


@contextmanager
def _worker(engine):
    """Run the store as a worker whose database is ``engine``."""
    with patch.object(store, "_engine_for", lambda *_a, **_k: engine):
        yield


@pytest.fixture
def sqlite_url(tmp_path):
    return f"sqlite:///{tmp_path / 'approvals.db'}"


def _sqlite(url):
    return _engine(url, connect_args={"check_same_thread": False, "timeout": 30})


@pytest.fixture
def workers(sqlite_url):
    first, second = _sqlite(sqlite_url), _sqlite(sqlite_url)
    yield first, second
    first.dispose()
    second.dispose()


def test_an_approval_kept_on_one_worker_is_seen_and_decided_on_another(workers):
    first, second = workers
    record = _record()
    with _worker(first):
        store.put(record)
    with _worker(second):
        listed = store.list_records("pending", 10)
        assert [r["id"] for r in listed] == [record["id"]]
        assert listed[0]["rendered_content"] == "systemctl restart nginx"
        assert listed[0]["host_ids"] == ["h1", "h2"]
        assert listed[0]["requesters"] == ["alice"]
        decided = store.decide(
            record["id"], _pending, {"status": "approved", "approver": "bob"}
        )
    assert decided["status"] == "approved" and decided["approver"] == "bob"
    assert decided["decided_at"].endswith("+00:00")
    with _worker(first):
        assert store.get(record["id"])["status"] == "approved"
        assert store.list_records("pending", 10) == []


def test_pending_approvals_survive_a_restart(sqlite_url):
    record = _record()
    before = _sqlite(sqlite_url)
    with _worker(before):
        store.put(record)
    before.dispose()  # the worker is gone
    after = _sqlite(sqlite_url)
    try:
        with _worker(after):
            assert store.get(record["id"])["status"] == "pending"
            assert (
                store.decide(
                    record["id"], _pending, {"status": "approved", "approver": "bob"}
                )["status"]
                == "approved"
            )
    finally:
        after.dispose()


def test_a_refused_check_changes_nothing(workers):
    first, _ = workers
    record = _record()
    with _worker(first):
        store.put(record)

        def own_run(rec):
            if "alice" in rec["requesters"]:
                raise Refused("own run")

        with pytest.raises(Refused):
            store.decide(
                record["id"], own_run, {"status": "approved", "approver": "alice"}
            )
        assert store.get(record["id"])["status"] == "pending"


def test_an_unknown_approval_is_none(workers):
    with _worker(workers[0]):
        assert store.decide("nope", _pending, {"status": "approved"}) is None
        assert store.get("nope") is None


def test_only_decision_columns_are_written(workers):
    record = _record()
    with _worker(workers[0]):
        store.put(record)
        decided = store.decide(
            record["id"],
            _pending,
            {"status": "rejected", "approver": "bob", "host_ids": ["evil"]},
        )
    assert decided["status"] == "rejected" and decided["host_ids"] == ["h1", "h2"]


def test_an_approval_past_its_time_expires(workers):
    first, second = workers
    old = _record(
        requested_at=_iso(-timedelta(hours=25)), expires_at=_iso(-timedelta(hours=1))
    )
    fresh = _record()
    with _worker(first):
        store.put(old)
        store.put(fresh)
    with _worker(second):
        expired = store.expire_due()
        assert [r["id"] for r in expired] == [old["id"]]
        assert expired[0]["status"] == "expired"
        assert store.expire_due() == []  # once
        assert [r["id"] for r in store.list_records("pending", 10)] == [fresh["id"]]


def test_deciding_an_approval_past_its_time_sees_it_expired(workers):
    record = _record(expires_at=_iso(-timedelta(seconds=1)))
    seen = []
    with _worker(workers[0]):
        store.put(record)

        def check(rec):
            seen.append(rec["status"])
            _pending(rec)

        with pytest.raises(Refused):
            store.decide(record["id"], check, {"status": "approved", "approver": "bob"})
        assert seen == ["expired"]
        assert store.get(record["id"])["status"] == "expired"


def test_a_record_without_expiry_is_refused(workers):
    with _worker(workers[0]), pytest.raises(ValueError):
        store.put(_record(expires_at=None))


def test_newest_first_and_every_status(workers):
    older = _record(requested_at=_iso(-timedelta(minutes=5)))
    newer = _record()
    with _worker(workers[0]):
        store.put(older)
        store.put(newer)
        store.decide(older["id"], _pending, {"status": "rejected", "approver": "bob"})
        assert [r["id"] for r in store.list_records(None, 10)] == [
            newer["id"],
            older["id"],
        ]
        assert [r["id"] for r in store.list_records("rejected", 10)] == [older["id"]]
        assert len(store.list_records(None, 1)) == 1


class _ThreadEngine:
    """``_engine_for`` that answers each racing thread with its own worker."""

    def __init__(self, threads, engines):
        self._threads = threads
        self._engines = engines

    def __call__(self, *_args, **_kwargs):
        ident = threading.current_thread()
        index = self._threads.index(ident) if ident in self._threads else 0
        return self._engines[index % len(self._engines)]


def _decisions():
    return [
        {"status": "approved" if i % 2 else "rejected", "approver": f"approver{i}"}
        for i in range(APPROVERS)
    ]


def _race_on(engines):
    record = _record()
    with _worker(engines[0]):
        store.put(record)
    decisions = _decisions()
    outcome = _race_by_thread(engines, record["id"], decisions)
    with _worker(engines[0]):
        final = store.get(record["id"])
    return outcome, final


def _race_by_thread(engines, approval_id, decisions):
    barrier = threading.Barrier(len(decisions))
    outcome = []
    lock = threading.Lock()

    def decide(changes):
        barrier.wait()
        try:
            store.decide(approval_id, _pending, changes)
            result = changes["approver"]
        except Refused:
            result = "refused"
        with lock:
            outcome.append(result)

    threads = [threading.Thread(target=decide, args=(c,)) for c in decisions]
    with patch.object(store, "_engine_for", _ThreadEngine(threads, engines)):
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
    return outcome


def test_two_approvers_at_once_on_two_workers_one_decides_on_sqlite(workers):
    real = store._locked  # pylint: disable=protected-access

    def slow(session, approval_id):
        row = real(session, approval_id)
        threading.Event().wait(0.2)  # every approver reads before any writes
        return row

    with patch.object(store, "_locked", slow):
        outcome, final = _race_on(list(workers))
    winners = [o for o in outcome if o != "refused"]
    assert len(outcome) == APPROVERS
    assert len(winners) == 1, outcome
    assert final["approver"] == winners[0]
    assert final["status"] == ("approved" if int(winners[0][-1]) % 2 else "rejected")


def test_the_services_bundle_hands_the_store_to_engines():
    assert proplus_services.build_services().script_approvals is store


# --- PostgreSQL: the row lock every worker shares ----------------------------


def _pg_admin(url):
    import psycopg

    base = url.rpartition("/")[0].replace("postgresql+psycopg://", "postgresql://")
    return psycopg.connect(f"{base}/postgres", autocommit=True)


@pytest.fixture
def pg_workers():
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
    engines = [
        _engine(f"{driver}/{_PG_SCRATCH}", pool_size=APPROVERS + 2) for _ in range(2)
    ]
    yield engines
    for engine in engines:
        engine.dispose()
    with _pg_admin(_DB_URL) as admin:
        # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query  # test fixture: DDL cannot be parameterized; _PG_SCRATCH is an internal constant
        admin.execute(f'DROP DATABASE IF EXISTS "{_PG_SCRATCH}"')


def test_two_approvers_at_once_on_two_workers_one_decides_on_postgresql(pg_workers):
    outcome, final = _race_on(pg_workers)
    winners = [o for o in outcome if o != "refused"]
    assert len(winners) == 1, outcome
    assert final["approver"] == winners[0]


def test_without_the_pending_condition_the_race_lets_several_decide(workers):
    """The race closed above is real: writing the decision whatever the
    status (the in-memory code before the fix) lets several approvers win."""

    def unconditional(session, approval_id, values):
        session.query(ScriptRunApproval).filter(
            ScriptRunApproval.id == approval_id
        ).update(values, synchronize_session=False)
        return True

    with patch.object(store, "_set_if_pending", unconditional), patch.object(
        store, "_locked", _slow_get
    ):
        outcome, _final = _race_on(list(workers))
    assert len([o for o in outcome if o != "refused"]) > 1, outcome


def _slow_get(session, approval_id):
    row = session.get(ScriptRunApproval, approval_id)
    threading.Event().wait(0.2)  # every approver reads before any writes
    return row
