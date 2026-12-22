# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Automation secret deletes OpenBAO refused are kept and retried (ROADMAP
28.5, Bryan's decision 2026-12-21).

Each "worker" is its own SQLAlchemy engine on one SQLite file, as two
uvicorn workers are.  OpenBAO is a stand-in that can be taken down."""

# pylint: disable=redefined-outer-name,import-outside-toplevel,protected-access

import json
import logging
import threading
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, inspect

from backend.persistence.db import Base
from backend.persistence.models import AutomationSecretDelete
from backend.persistence.tenant_context import get_active_tenant, tenant_scope
from backend.services import automation_secret_deletes as pending
from backend.services import automation_secrets as secrets
from backend.services.vault_service import VaultError

VALUE = "hunter2-do-not-store"
TENANT_A = "11111111-1111-4111-8111-111111111111"
TENANT_B = "22222222-2222-4222-8222-222222222222"
T0 = datetime(2026, 12, 21, 12, 0, 0)


class _Vault:
    """OpenBAO stand-in: keeps paths, can be down, counts delete calls."""

    def __init__(self):
        self.kept = {}
        self.down = False
        self.deletes = []
        self.lock = threading.Lock()

    def store_secret(self, secret_name, secret_data, secret_type, secret_subtype):
        del secret_name
        if self.down:
            raise VaultError("sealed", transient=True)
        path = f"kv/data/secrets/{secret_type}/{secret_subtype}/{len(self.kept)}"
        self.kept[path] = secret_data
        return {"vault_path": path}

    def delete_secret(self, path):
        with self.lock:
            self.deletes.append((get_active_tenant(), path))
        if self.down:
            raise VaultError("Cannot connect to vault server", transient=True)
        self.kept.pop(path, None)  # gone already: fine, as OpenBAO answers
        return True


def _engine(url):
    engine = create_engine(
        url, connect_args={"check_same_thread": False, "timeout": 30}
    )
    Base.metadata.create_all(engine, tables=[AutomationSecretDelete.__table__])
    return engine


@pytest.fixture
def workers(tmp_path, monkeypatch):
    # Rows are recorded "now": pin it to T0, or every retry time the tests
    # compute against T0 drifts with the calendar (failed from 2026-12-22).
    monkeypatch.setattr(pending, "_now", lambda: T0)
    url = f"sqlite:///{tmp_path / 'tenant.db'}"
    pair = [_engine(url) for _ in range(2)]
    yield pair
    for engine in pair:
        engine.dispose()


def _in(engine):
    """Requests on ``engine`` (the active tenant's database)."""
    return patch.object(pending, "get_request_engine", lambda: engine)


def _rows(engine):
    with pending._session(engine) as session:
        return session.query(AutomationSecretDelete).all()


def _kept_secret(vault, tenant="server"):
    path = f"kv/data/secrets/automation/{tenant}/{len(vault.kept)}"
    vault.kept[path] = json.dumps({"token": VALUE})
    return path


def test_a_delete_that_fails_is_retried_until_it_succeeds(workers):
    engine, _ = workers
    vault = _Vault()
    path = _kept_secret(vault)
    vault.down = True
    with _in(engine):
        secrets.delete(path, vault=vault)
        assert pending.pending_count() == 1
    assert path in vault.kept

    # Still down at the first retry: tried, kept, tried later.
    assert pending.retry_due(engine, now=T0 + timedelta(days=1), vault=vault) == {
        "done": 0,
        "failed": 1,
    }
    (row,) = _rows(engine)
    assert row.attempts == 1
    assert row.next_attempt_at == T0 + timedelta(days=1) + pending.backoff(1)
    # Not due yet: not tried again.
    calls = len(vault.deletes)
    pending.retry_due(engine, now=T0 + timedelta(days=1), vault=vault)
    assert len(vault.deletes) == calls

    vault.down = False
    later = T0 + timedelta(days=2)
    assert pending.retry_due(engine, now=later, vault=vault) == {"done": 1, "failed": 0}
    assert path not in vault.kept
    assert not _rows(engine)


def test_a_delete_that_works_keeps_nothing(workers):
    engine, _ = workers
    vault = _Vault()
    path = _kept_secret(vault)
    with _in(engine):
        secrets.delete(path, vault=vault)
        assert pending.pending_count() == 0
    assert path not in vault.kept


def test_already_gone_counts_as_done(workers):
    engine, _ = workers
    with _in(engine):
        pending.record("kv/data/secrets/automation/server/gone", now=T0)

    class _Gone(_Vault):
        def delete_secret(self, path):
            raise VaultError("not found", status_code=404)

    assert pending.retry_due(engine, now=T0 + timedelta(hours=1), vault=_Gone()) == {
        "done": 1,
        "failed": 0,
    }
    assert not _rows(engine)
    # OpenBAO's own "nothing there" (the vault service answers True).
    with _in(engine):
        pending.record("kv/data/secrets/automation/server/none", now=T0)
    pending.retry_due(engine, now=T0 + timedelta(hours=1), vault=_Vault())
    assert not _rows(engine)


def test_two_workers_retry_each_row_once(workers):
    first, second = workers
    vault = _Vault()
    vault.down = True
    paths = [f"kv/data/secrets/automation/server/{i}" for i in range(8)]
    with _in(first):
        for path in paths:
            pending.record(path, now=T0)
    now = T0 + timedelta(hours=1)
    threads = [
        threading.Thread(target=pending.retry_due, args=(e, now, vault))
        for e in (first, second, first, second)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    tried = [p for _t, p in vault.deletes]
    assert sorted(tried) == sorted(paths), tried  # each once, none twice
    assert {row.attempts for row in _rows(first)} == {1}


def test_backoff_grows_and_is_capped():
    steps = [pending.backoff(n) for n in range(12)]
    assert steps[0] == timedelta(seconds=pending.RETRY_FIRST_SECONDS)
    assert steps == sorted(steps)
    assert steps[-1] == timedelta(seconds=pending.RETRY_MAX_SECONDS)
    assert pending.backoff(10_000) == timedelta(seconds=pending.RETRY_MAX_SECONDS)


def test_a_failed_retry_is_logged_once_per_row(workers, caplog):
    engine, _ = workers
    vault = _Vault()
    vault.down = True
    with _in(engine):
        pending.record("kv/data/secrets/automation/server/a", now=T0)
        pending.record("kv/data/secrets/automation/server/b", now=T0)
    with caplog.at_level(logging.DEBUG, logger=pending.logger.name):
        now = T0
        for _ in range(4):
            now += timedelta(days=1)
            pending.retry_due(engine, now=now, vault=vault)
    warnings = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and r.name == pending.logger.name
    ]
    assert len(warnings) == 2  # one per row, not one per pass
    assert all(row.attempts == 4 for row in _rows(engine))


def test_nothing_secret_is_ever_stored_or_logged(workers, caplog):
    engine, _ = workers
    vault = _Vault()
    path = secrets.put({"token": VALUE}, vault=vault)
    vault.down = True
    with caplog.at_level(logging.DEBUG):
        with _in(engine):
            secrets.delete(path, vault=vault)
        pending.retry_due(engine, now=T0 + timedelta(days=1), vault=vault)
    columns = {
        c["name"] for c in inspect(engine).get_columns("automation_secret_delete")
    }
    assert columns == {
        "id", "secret_ref", "created_at", "attempts", "next_attempt_at", "warned",
    }  # fmt: skip
    (row,) = _rows(engine)
    stored = " ".join(str(getattr(row, c)) for c in columns)
    assert row.secret_ref == path
    assert VALUE not in stored
    assert VALUE not in caplog.text


def _tenant_db(tmp_path, name):
    return _engine(f"sqlite:///{tmp_path / name}")


def test_each_tenant_is_retried_in_its_own_scope(tmp_path):
    engines = {
        None: _tenant_db(tmp_path, "bootstrap.db"),
        TENANT_A: _tenant_db(tmp_path, "a.db"),
        TENANT_B: _tenant_db(tmp_path, "b.db"),
    }
    path_a = f"kv/data/secrets/automation/{TENANT_A}/1"
    path_b = f"kv/data/secrets/automation/{TENANT_B}/1"
    for tenant, path in ((TENANT_A, path_a), (TENANT_B, path_b)):
        with _in(engines[tenant]), tenant_scope(tenant):
            pending.record(path, now=T0)
    # A path of tenant B in tenant A's database (never written so; copied):
    # dropped, never deleted with A's credentials.
    with _in(engines[TENANT_A]), tenant_scope(TENANT_A):
        pending.record(path_b, now=T0)
    with _in(engines[TENANT_A]), tenant_scope(TENANT_A):
        assert pending.pending_count() == 2
    with _in(engines[TENANT_B]), tenant_scope(TENANT_B):
        assert pending.pending_count() == 1

    vault = _Vault()

    def databases():
        for tenant, engine in engines.items():
            from sqlalchemy.orm import sessionmaker

            yield (tenant or "bootstrap", tenant, sessionmaker(bind=engine)())

    real = secrets.try_delete
    with patch.object(pending, "iter_host_databases", databases), patch.object(
        pending, "_now", lambda: T0 + timedelta(hours=1)
    ), patch.object(
        secrets, "try_delete", lambda ref, vault=None, fake=vault: real(ref, fake)
    ):
        assert pending.run_one_tick() == {"done": 2, "failed": 0}
    assert sorted(vault.deletes) == sorted([(TENANT_A, path_a), (TENANT_B, path_b)])
    for engine in engines.values():
        assert not _rows(engine)
        engine.dispose()


def test_a_tenant_that_fails_does_not_stop_the_others(tmp_path):
    good = _tenant_db(tmp_path, "good.db")
    with _in(good):
        pending.record("kv/data/secrets/automation/server/x", now=T0)

    class _Broken:
        def get_bind(self):
            raise RuntimeError("tenant database unreachable")

        def close(self):
            pass

    def databases():
        from sqlalchemy.orm import sessionmaker

        yield ("broken", TENANT_A, _Broken())
        yield ("bootstrap", None, sessionmaker(bind=good)())

    vault = _Vault()
    real = secrets.try_delete
    with patch.object(pending, "iter_host_databases", databases), patch.object(
        pending, "_now", lambda: T0 + timedelta(hours=1)
    ), patch.object(
        secrets, "try_delete", lambda ref, vault=None, fake=vault: real(ref, fake)
    ):
        assert pending.run_one_tick()["done"] == 1
    good.dispose()


def test_recording_twice_keeps_one_row(workers):
    engine, other = workers
    with _in(engine):
        assert pending.record("kv/p", now=T0)
    with _in(other):
        assert pending.record("kv/p", now=T0)
    assert len(_rows(engine)) == 1
    assert not pending.record("")


def test_a_path_that_cannot_be_kept_is_logged_for_an_administrator(caplog):
    broken = create_engine("sqlite://")  # no table
    with _in(broken), caplog.at_level(logging.ERROR):
        assert not pending.record("kv/data/secrets/automation/server/9")
        assert pending.pending_count() is None
    assert "kv/data/secrets/automation/server/9" in caplog.text
    broken.dispose()


def test_the_tick_runs_on_the_leader_only():
    pending._TASK = None
    with patch.object(pending, "singleton_task") as singleton:
        singleton.return_value.done.return_value = False
        task = pending.start()
        assert pending.start() is task  # not started twice
        coro = singleton.call_args.args[0]
        coro.close()
    assert singleton.call_count == 1
    pending._TASK = None
    with patch.object(
        pending, "singleton_task", side_effect=RuntimeError("x")
    ) as broken:
        assert pending.start() is None
    assert broken.call_args.args[0].cr_frame is None  # closed, not leaked
