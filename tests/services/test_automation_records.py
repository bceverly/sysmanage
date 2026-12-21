# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The automation engine's scripts, versions, runs and schedules kept in the
database (ROADMAP 28.5, Bryan's decision 2026-12-21), and the secret values
kept in OpenBAO instead.

Each "worker" here is its own SQLAlchemy engine (its own connection pool) on
one database file, as two uvicorn workers are: what one keeps the other
sees, a script edit of a version that moved on is refused, two results of
one run recorded at once both land, and a schedule's minute is claimed once.
On SQLite always; the concurrent result race on PostgreSQL (the row lock)
when ``DATABASE_URL`` points at a server, as in CI."""

# pylint: disable=redefined-outer-name,import-outside-toplevel

import json
import os
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine, text

from backend.api import proplus_services
from backend.persistence.db import Base
from backend.persistence.models import (
    AutomationExecution,
    AutomationSchedule,
    AutomationScript,
    AutomationScriptVersion,
)
from backend.services import automation_records as store
from backend.services import automation_secrets as secrets

_DB_URL = os.environ.get("DATABASE_URL", "")
_PG_SCRATCH = "sysmanage_automationrecords"
_TABLES = [
    AutomationScript.__table__,
    AutomationScriptVersion.__table__,
    AutomationExecution.__table__,
    AutomationSchedule.__table__,
]
HOSTS = 6


def _iso(delta=timedelta()):
    return (datetime.now(timezone.utc).replace(microsecond=0) + delta).isoformat()


def _engine(url, **kwargs):
    engine = create_engine(url, **kwargs)
    Base.metadata.create_all(engine, tables=_TABLES)
    return engine


@contextmanager
def _worker(engine):
    with patch.object(store, "_engine_for", lambda *_a, **_k: engine):
        yield


@pytest.fixture
def workers(tmp_path):
    url = f"sqlite:///{tmp_path / 'automation.db'}"
    pair = [
        _engine(url, connect_args={"check_same_thread": False, "timeout": 30})
        for _ in range(2)
    ]
    yield pair
    for engine in pair:
        engine.dispose()


def _script(**over):
    record = {
        "id": str(uuid.uuid4()), "name": "rotate", "description": None,
        "shell": "bash", "content": "login ${token}",
        "parameters": [{"name": "token", "type": "secret", "default": "********"}],
        "timeout_seconds": 60, "requires_approval": False, "tags": ["ops"],
        "version": 1, "created_by": "alice", "created_at": _iso(),
        "updated_at": _iso(), "secret_ref": "kv/data/secrets/automation/server/1",
    }  # fmt: skip
    record.update(over)
    return record


def _run(**over):
    record = {
        "id": str(uuid.uuid4()), "script_id": "s1", "script_version": 1,
        "requested_by": "alice", "requested_at": _iso(), "status": "queued",
        "parameter_values": {"unit": "nginx"},
        "rendered_content": "systemctl restart nginx",
        "host_results": [
            {"host_id": f"h{i}", "status": "sent"} for i in range(HOSTS)
        ],
        "approval_id": None, "shell": "bash", "timeout_seconds": 60,
    }  # fmt: skip
    record.update(over)
    return record


def test_a_script_kept_by_one_worker_is_edited_by_another(workers):
    first, second = workers
    record = _script()
    with _worker(first):
        store.script_save(record)
    with _worker(second):
        current = store.script_get(record["id"])
        assert current["parameters"][0]["default"] == "********"
        assert current["tags"] == ["ops"]
        snapshot = {
            "script_id": current["id"], "version": 1, "content": current["content"],
            "parameters": current["parameters"], "shell": "bash",
            "timeout_seconds": 60, "requires_approval": False, "created_by": "alice",
            "created_at": current["created_at"], "secret_ref": current["secret_ref"],
        }  # fmt: skip
        store.script_save(
            dict(current, version=2, content="login ${token} --v2", secret_ref=None),
            snapshot,
            expected_version=1,
        )
    with _worker(first):
        assert store.script_get(record["id"])["version"] == 2
        assert [v["version"] for v in store.script_versions(record["id"])] == [1]
        assert store.script_version(record["id"], 1)["content"] == "login ${token}"
        assert [s["id"] for s in store.script_list()] == [record["id"]]


def test_an_edit_of_a_version_that_moved_on_is_refused(workers):
    first, second = workers
    record = _script()
    with _worker(first):
        store.script_save(record)
    with _worker(second):
        store.script_save(dict(record, version=2), expected_version=1)
    with _worker(first):  # read version 1 before the other edit
        with pytest.raises(store.Conflict):
            store.script_save(dict(record, version=2, content="x"), expected_version=1)
        with pytest.raises(store.Conflict):
            store.script_save(record)  # a second "new" script with the same id
        assert store.script_get(record["id"])["content"] == "login ${token}"


def test_deleting_a_script_answers_its_openbao_paths(workers):
    first, _ = workers
    record = _script()
    with _worker(first):
        store.script_save(record)
        store.script_save(
            dict(record, version=2, secret_ref="kv/2"),
            {"script_id": record["id"], "version": 1, "content": "x",
             "parameters": [], "shell": "bash", "timeout_seconds": 1,
             "requires_approval": False, "secret_ref": record["secret_ref"]},
            expected_version=1,
        )  # fmt: skip
        assert sorted(store.script_delete(record["id"])) == sorted(
            ["kv/2", record["secret_ref"]]
        )
        assert store.script_get(record["id"]) is None
        assert store.script_versions(record["id"]) == []
        assert store.script_delete(record["id"]) is None


def test_a_run_recorded_by_one_worker_takes_results_from_another(workers):
    first, second = workers
    record = _run()
    with _worker(first):
        store.execution_put(record)

    def finish(host):
        def change(run):
            for result in run["host_results"]:
                if result["host_id"] == host:
                    result["status"] = "succeeded"
            return run

        return change

    with _worker(second):
        store.execution_update(record["id"], finish("h0"), host_id="h0")
        assert (
            store.execution_update(record["id"], lambda _r: None)["id"] == record["id"]
        )
        assert store.execution_update("nope", finish("h0")) is None
    with _worker(first):
        store.execution_update(record["id"], finish("h1"))
        got = store.execution_get(record["id"])
        assert [r["status"] for r in got["host_results"]][:2] == ["succeeded"] * 2
        assert got["requested_at"].endswith("+00:00")
        listed = store.execution_list(status="queued")
        assert [r["id"] for r in listed] == [record["id"]]
        assert store.execution_list(script_id="other") == []


def test_a_schedules_minute_is_claimed_once_across_workers(workers):
    first, second = workers
    record = {
        "id": str(uuid.uuid4()), "name": "nightly", "script_id": "s1",
        "host_ids": ["h1"], "parameter_values": {"token": "********"},
        "cron": "* * * * *", "enabled": True, "created_by": "carol",
        "created_at": _iso(), "secret_ref": "kv/9",
    }  # fmt: skip
    now = datetime.now(timezone.utc).replace(second=30, microsecond=0)
    with _worker(first):
        store.schedule_put(record)
        assert store.schedule_claim(record["id"], now) is True
    with _worker(second):
        assert store.schedule_claim(record["id"], now) is False  # same minute
        assert store.schedule_claim(record["id"], now + timedelta(minutes=1)) is True
        store.schedule_mark(record["id"], "queued")
        got = store.schedule_get(record["id"])
        assert got["last_status"] == "queued" and got["host_ids"] == ["h1"]
        assert [s["id"] for s in store.schedule_list()] == [record["id"]]
        assert store.schedule_delete(record["id"])["secret_ref"] == "kv/9"
        assert store.schedule_delete(record["id"]) is None


def test_many_loops_claiming_at_once_fire_the_schedule_once(workers):
    first = workers[0]
    record = {
        "id": str(uuid.uuid4()), "name": "n", "script_id": "s1", "host_ids": [],
        "parameter_values": {}, "cron": "* * * * *", "enabled": True,
    }  # fmt: skip
    with _worker(first):
        store.schedule_put(record)
    now = datetime.now(timezone.utc)
    claimed = []
    barrier = threading.Barrier(4)

    def claim(engine):
        with _worker(engine):
            barrier.wait()
            claimed.append(store.schedule_claim(record["id"], now))

    threads = [threading.Thread(target=claim, args=(e,)) for e in workers * 2]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert claimed.count(True) == 1, claimed


def test_the_tick_runs_in_each_tenant_database():
    calls = []

    class _Session:
        def close(self):
            calls.append("closed")

    tenants = [("bootstrap", None, _Session()), ("t1", "tenant-1", _Session())]
    seen = []
    from backend.persistence.tenant_context import get_active_tenant

    with patch.object(store, "iter_host_databases", lambda: iter(tenants)):
        for label in store.scopes():
            seen.append((label, get_active_tenant()))
    assert seen[1] == ("t1", "tenant-1")
    assert calls == ["closed", "closed"]


def test_the_services_bundle_hands_both_to_engines():
    bundle = proplus_services.build_services()
    assert bundle.automation_records is store
    assert bundle.automation_secrets is secrets


# --- secret values in OpenBAO ------------------------------------------------------


class _Vault:
    def __init__(self):
        self.kept = {}
        self.down = False

    def store_secret(self, secret_name, secret_data, secret_type, secret_subtype):
        if self.down:
            raise RuntimeError("sealed")
        path = f"kv/data/secrets/{secret_type}/{secret_subtype}/{len(self.kept)}"
        self.kept[path] = secret_data
        return {"vault_path": path}

    def retrieve_secret(self, path):
        if self.down or path not in self.kept:
            raise RuntimeError("gone")
        return {"content": self.kept[path]}

    def delete_secret(self, path):
        if self.down:
            raise RuntimeError("sealed")
        self.kept.pop(path, None)


def test_secret_values_go_to_openbao_and_come_back(caplog):
    vault = _Vault()
    ref = secrets.put({"token": "hunter2"}, vault=vault)
    assert ref.startswith("kv/data/secrets/automation/server/")
    assert secrets.get(ref, vault=vault) == {"token": "hunter2"}
    secrets.delete(ref, vault=vault)
    assert vault.kept == {}
    with pytest.raises(secrets.Unavailable):
        secrets.get(ref, vault=vault)
    assert "hunter2" not in caplog.text


def test_openbao_down_is_unavailable_and_never_logs_the_value(caplog):
    vault = _Vault()
    vault.down = True
    with pytest.raises(secrets.Unavailable):
        secrets.put({"token": "hunter2"}, vault=vault)
    with patch("backend.services.automation_secret_deletes.record") as keep:
        secrets.delete("kv/data/secrets/automation/server/0", vault=vault)  # no raise
    keep.assert_called_once_with("kv/data/secrets/automation/server/0")
    assert "hunter2" not in caplog.text


def test_another_tenants_secret_is_never_read_or_deleted():
    vault = _Vault()
    other = "kv/data/secrets/automation/11111111-1111-4111-8111-111111111111/0"
    vault.kept[other] = json.dumps({"token": "theirs"})
    from backend.persistence.tenant_context import tenant_scope

    with tenant_scope("22222222-2222-4222-8222-222222222222"):
        with pytest.raises(secrets.Unavailable):
            secrets.get(other, vault=vault)
        secrets.delete(other, vault=vault)
    assert other in vault.kept


def test_values_that_are_not_an_object_are_unavailable():
    vault = _Vault()
    vault.kept["kv/x"] = "not json"
    with pytest.raises(secrets.Unavailable):
        secrets.get("kv/x", vault=vault)


# --- PostgreSQL: the row lock every worker shares -----------------------------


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
        _engine(f"{driver}/{_PG_SCRATCH}", pool_size=HOSTS + 2) for _ in range(2)
    ]
    yield engines
    for engine in engines:
        engine.dispose()
    with _pg_admin(_DB_URL) as admin:
        # nosemgrep: python.lang.security.audit.formatted-sql-query.formatted-sql-query,python.sqlalchemy.security.sqlalchemy-execute-raw-query.sqlalchemy-execute-raw-query  # test fixture: DDL cannot be parameterized; _PG_SCRATCH is an internal constant
        admin.execute(f'DROP DATABASE IF EXISTS "{_PG_SCRATCH}"')


def test_results_of_every_host_at_once_all_land_on_postgresql(pg_workers):
    """Six hosts' results recorded at the same moment on two workers: the
    row lock makes each wait for the one before, so none is lost."""
    record = _run()
    with _worker(pg_workers[0]):
        store.execution_put(record)
    barrier = threading.Barrier(HOSTS)

    def finish(index):
        def change(run):
            threading.Event().wait(0.05)  # read, then write a moment later
            run["host_results"][index]["status"] = "succeeded"
            return run

        with _worker(pg_workers[index % 2]):
            barrier.wait()
            store.execution_update(record["id"], change)

    threads = [threading.Thread(target=finish, args=(i,)) for i in range(HOSTS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    with _worker(pg_workers[0]):
        final = store.execution_get(record["id"])
    assert {r["status"] for r in final["host_results"]} == {"succeeded"}
    with pg_workers[0].connect() as conn:
        assert (
            conn.execute(text("SELECT count(*) FROM automation_execution")).scalar()
            == 1
        )
