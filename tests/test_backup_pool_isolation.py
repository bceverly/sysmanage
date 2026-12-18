# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Backup multi-tenancy isolation (ROADMAP 27.4): two tenants on one pool.

Each tenant has its own database (two SQLite databases here, as in the silo
model), its own directory on the pool and its own keys.  Neither can list,
read or mount the other's backups, and neither's keys open the other's
repositories -- at the level the server decides it: what each database
holds, which paths each side's job files name, which runs and keys a host
can ask for, and which OpenBAO references are released.  The storage side's
enforcement (exports per host, the confined storage agent) is the lab
proof's.

The control-plane half runs against the compiled ``multitenancy_engine``
(``SYSMANAGE_MT_ENGINE_SO`` points at a scratch build; otherwise the
installed one) and skips with an engine that predates backup pools."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import contextlib
import importlib.util
import os
import sys
import uuid
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.auth.auth_handler import sign_jwt
from backend.persistence import models
from backend.persistence.db import Base
from backend.persistence.models import TENANT_STATUS_ACTIVE, RegistryTenant
from backend.persistence.partitions import get_registry_db
from backend.persistence.tenant_context import tenant_scope
from backend.services import backup_jobs as jobs
from backend.services import backup_key_release as key_release
from backend.services import backup_keys_read
from backend.services import backup_results
from backend.services import backup_views as views
from backend.services import tenant_secret_scope as scope
from tests.services.test_backup_results import _setup

GB = 1_000_000_000
ACME, GLOBEX = str(uuid.uuid4()), str(uuid.uuid4())
POOL_BODY = {
    "name": "Pool one", "location": "Rack 4", "kind": "shared",
    "capacity_bytes": 1000 * GB, "storage_root": "/srv/backups",
    "host_mount_point": "/mnt/sysmanage-backups", "zfs_dataset_root": "tank/backups",
    "seal_mode": "zfs_snapshot", "transport": "proxy", "proxy_port": 8443,
    "default_quota_bytes": 100 * GB, "default_min_keep_last": 14,
}  # fmt: skip


def _key_ref(tenant):
    return f"secret/data/secrets/backup_key/{tenant}/{uuid.uuid4()}"


@pytest.fixture
def tenant_dbs():
    """One database per tenant, as the silo model has it."""
    engines, sessions = {}, {}
    for tenant in (ACME, GLOBEX):
        engine = create_engine(
            "sqlite://", connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )  # fmt: skip
        Base.metadata.create_all(engine)
        engines[tenant] = engine
        sessions[tenant] = sessionmaker(bind=engine)()
    yield engines, sessions
    for tenant in (ACME, GLOBEX):
        sessions[tenant].close()
        engines[tenant].dispose()


def _tenant_setup(session, slug, key_tenant):
    """A backed-up host on the tenant's pool directory, encrypted with a key
    under ``key_tenant``'s OpenBAO path, and one pending restore run."""
    s = _setup(session)
    s.target.pool_id = uuid.uuid4()
    s.target.storage_path = f"/srv/backups/{slug}"
    s.target.zfs_dataset = f"tank/backups/{slug}"
    s.policy.encrypt_public_key = "PUBLIC"
    s.policy.encrypt_fingerprint = "F" * 40
    s.policy.encrypt_key_ref = _key_ref(key_tenant)
    s.policy.repository_dir = f"{jobs.repo_dir(s.host)}-enc"
    run = models.BackupRun(
        id=uuid.uuid4(), policy_id=s.policy.id, host_id=s.host.id, action="restore",
        status="running", queued_at=datetime(2026, 12, 1), parameters='{"needs_key": true}',
    )  # fmt: skip
    session.add(run)
    session.commit()
    s.run = run
    return s


# ---------------------------------------------------------------------------
# The server's side: what each tenant's database holds and hands out
# ---------------------------------------------------------------------------


def test_neither_tenant_lists_the_others_backups(tenant_dbs):
    _engines, db = tenant_dbs
    a = _tenant_setup(db[ACME], "acme", ACME)
    b = _tenant_setup(db[GLOBEX], "globex", GLOBEX)
    seen_a = views.overview(db[ACME])
    seen_b = views.overview(db[GLOBEX])
    assert [t["storage_path"] for t in seen_a["targets"]] == ["/srv/backups/acme"]
    assert [t["storage_path"] for t in seen_b["targets"]] == ["/srv/backups/globex"]
    assert {h["host_id"] for h in seen_a["hosts"]} >= {str(a.host.id)}
    assert str(b.host.id) not in {h["host_id"] for h in seen_a["hosts"]}
    assert db[ACME].get(models.BackupPolicy, b.policy.id) is None


def test_job_files_name_only_the_tenants_own_directory(tenant_dbs):
    _engines, db = tenant_dbs
    a = _tenant_setup(db[ACME], "acme", ACME)
    b = _tenant_setup(db[GLOBEX], "globex", GLOBEX)
    store_a = jobs.storage_configuration(a.policy, a.target, a.host)
    store_b = jobs.storage_configuration(b.policy, b.target, b.host)
    assert store_a["target"]["mount_point"] == "/srv/backups/acme"
    assert store_b["target"]["mount_point"] == "/srv/backups/globex"
    # Each host's repository is its own directory inside its tenant's.
    assert store_a["target"]["repo_dir"] != store_b["target"]["repo_dir"] or (
        store_a["target"]["mount_point"] != store_b["target"]["mount_point"]
    )
    host_a = jobs.host_configuration(a.policy, a.target, a.host)
    assert "globex" not in str(host_a) and "globex" not in str(store_a)


def test_a_host_cannot_reach_the_other_tenants_runs_or_keys(tenant_dbs):
    _engines, db = tenant_dbs
    _tenant_setup(db[ACME], "acme", ACME)
    b = _tenant_setup(db[GLOBEX], "globex", GLOBEX)
    # Globex's host, asking through acme's database (where its message would
    # land if it were mis-routed): no such run, so no key and no result.
    with pytest.raises(key_release.KeyRefused) as refused:
        key_release.release(db[ACME], str(b.host.id), str(b.run.id))
    assert refused.value.status == 404
    payload = {"run_id": str(b.run.id), "action": "restore", "status": "ok"}
    assert backup_results.record_result(db[ACME], b.host.id, payload) is None


def test_one_tenants_key_never_opens_the_others_repository(tenant_dbs):
    _engines, db = tenant_dbs
    # A tampered row: acme's policy names globex's key.
    a = _tenant_setup(db[ACME], "acme", GLOBEX)
    vault = MagicMock()
    with tenant_scope(ACME), pytest.raises(backup_keys_read.BackupKeyReadError):
        backup_keys_read.secret_keys(a.policy, db=db[ACME], vault=vault)
    vault.retrieve_secret.assert_not_called()  # OpenBAO was never asked
    with patch.object(
        key_release.host_tenant_index,
        "tenant_for_host",
        return_value=ACME), patch.object(  # fmt: skip
        key_release,
        "_check_run",
    ), pytest.raises(key_release.KeyRefused):
        key_release.release(db[ACME], str(a.host.id), str(a.run.id))


def test_the_tenants_own_key_and_the_servers_older_keys_are_released(tenant_dbs):
    _engines, db = tenant_dbs
    a = _tenant_setup(db[ACME], "acme", ACME)
    # nosemgrep: detected-pgp-private-key-block -- a truncated armor header as test input, no key material
    armored = "-----BEGIN PGP PRIVATE KEY BLOCK-----\nx\n"
    vault = MagicMock()
    vault.retrieve_secret.return_value = {"content": armored}
    with tenant_scope(ACME):
        assert backup_keys_read.secret_keys(a.policy, db=db[ACME], vault=vault) == [
            armored
        ]
        a.policy.encrypt_key_ref = _key_ref("server")  # from before multi-tenancy
        assert backup_keys_read.secret_keys(a.policy, db=db[ACME], vault=vault) == [
            armored
        ]


def test_secret_references_are_scoped_by_tenant():
    ref = _key_ref(GLOBEX)
    assert scope.reference_scope(ref) == GLOBEX
    assert scope.is_foreign(ref, ACME) is True
    assert scope.is_foreign(ref, GLOBEX) is False
    assert scope.is_foreign(ref, None) is False  # single-tenant: no tenants
    assert scope.is_foreign(_key_ref("server"), ACME) is False
    assert scope.reference_scope("not/a/reference") is None
    with pytest.raises(scope.ForeignSecret):
        scope.refuse_foreign(ref, ACME)


# ---------------------------------------------------------------------------
# The operator's side: the control plane (the compiled engine)
# ---------------------------------------------------------------------------


def _load_engine():
    path = os.environ.get("SYSMANAGE_MT_ENGINE_SO")
    if path:
        spec = importlib.util.spec_from_file_location("multitenancy_engine", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["multitenancy_engine"] = mod
        spec.loader.exec_module(mod)
        return mod
    from tests._engine_loader import load_engine  # noqa: PLC0415

    try:
        return load_engine("multitenancy_engine")
    except Exception:  # pylint: disable=broad-except
        return None


def _no_real_openbao():
    raise AssertionError("a test reached the real OpenBAO")


@pytest.fixture
def pool_engine(monkeypatch, db_session, tenant_dbs):
    mod = _load_engine()
    if mod is None or not hasattr(mod, "_add_backup_pool_routes"):
        pytest.skip("this multitenancy_engine build predates backup storage pools")
    engines, _sessions = tenant_dbs
    monkeypatch.setattr(
        mod, "_tenant_sessionmaker", lambda tid: sessionmaker(bind=engines[str(tid)])
    )
    monkeypatch.setattr(mod, "_require_provision_admin", lambda user: None)
    # Never the real OpenBAO: unpatched, pool assignment made a real
    # sysmanage-backup-<id> mount and policy for each test tenant in whatever
    # OpenBAO the machine's sysmanage.yaml names (found 2026-12-02: 15 left on
    # the dev server's).
    vault_asked = []
    monkeypatch.setattr(mod, "ensure_tenant_backup_vault_quietly", vault_asked.append)
    monkeypatch.setattr(mod, "_oss_vault", _no_real_openbao)
    audits = []
    monkeypatch.setattr(mod, "_audit_backup_storage",
                        lambda *args, **kwargs: audits.append(args[1]))  # fmt: skip

    @contextlib.contextmanager
    def registry(partition=None):
        yield db_session

    monkeypatch.setattr("backend.persistence.partitions.partition_session", registry)
    for tenant, slug in ((ACME, "acme"), (GLOBEX, "globex")):
        db_session.add(RegistryTenant(id=uuid.UUID(tenant), name=slug.title(),
                                      slug=slug, status=TENANT_STATUS_ACTIVE))  # fmt: skip
    db_session.commit()
    app = FastAPI()
    app.include_router(mod.get_multitenancy_engine_router(), prefix="/api/v1")

    def _override():
        yield db_session

    app.dependency_overrides[get_registry_db] = _override
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {sign_jwt('admin@example.com')}"})
    return mod, client, audits


@pytest.fixture(autouse=True)
def _sessions_are_live(monkeypatch):
    """Not a session test (28.5 liveness is tests/test_sessions_28_5.py):
    the tokens here name users and tenants this test does not register."""
    monkeypatch.setattr(
        "backend.auth.session_state.session_is_live", lambda payload: True
    )


CP = "/api/v1/control-plane"


def _two_tenants_on_one_pool(client):
    pool = client.post(f"{CP}/backup-pools", json=POOL_BODY)
    assert pool.status_code == 201, pool.text
    pool_id = pool.json()["id"]
    placed = {}
    for tenant in (ACME, GLOBEX):
        resp = client.put(
            f"{CP}/tenants/{tenant}/backup-storage", json={"pool_id": pool_id}
        )
        assert resp.status_code == 200, resp.text
        placed[tenant] = resp.json()
    return pool_id, placed


def test_two_tenants_on_one_pool_get_disjoint_directories(pool_engine, tenant_dbs):
    mod, client, audits = pool_engine
    _engines, db = tenant_dbs
    placed = _two_tenants_on_one_pool(client)[1]
    assert placed[ACME]["storage_path"] == "/srv/backups/acme"
    assert placed[GLOBEX]["storage_path"] == "/srv/backups/globex"
    assert mod.backup_paths_disjoint([p["storage_path"] for p in placed.values()])
    for tenant, slug, other in ((ACME, "acme", "globex"), (GLOBEX, "globex", "acme")):
        rows = db[tenant].query(models.BackupTarget).all()
        assert [(t.storage_path, t.zfs_dataset, bool(t.is_default)) for t in rows] == [
            (f"/srv/backups/{slug}", f"tank/backups/{slug}", True)
        ]
        quota = db[tenant].query(models.BackupQuota).one()
        assert (quota.quota_bytes, quota.min_keep_last) == (100 * GB, 14)
        assert all(other not in (t.storage_path or "") for t in rows)
    assert audits.count("Tenant placed on backup storage pool") == 2


def test_quotas_are_per_tenant(pool_engine, tenant_dbs):
    _mod, client, _audits = pool_engine
    _engines, db = tenant_dbs
    _two_tenants_on_one_pool(client)
    resp = client.patch(f"{CP}/tenants/{ACME}/backup-quota",
                        json={"quota_bytes": 50 * GB, "alert_percent": 80})  # fmt: skip
    assert resp.status_code == 200 and resp.json()["quota_bytes"] == 50 * GB
    db[GLOBEX].expire_all()
    assert db[GLOBEX].query(models.BackupQuota).one().quota_bytes == 100 * GB
    pools = client.get(f"{CP}/backup-pools").json()
    assert pools[0]["allocated_bytes"] == 150 * GB
    bad = client.patch(f"{CP}/tenants/{ACME}/backup-quota", json={"alert_percent": 0})
    assert bad.status_code == 400


def test_usage_is_metered_per_tenant_for_billing(pool_engine, tenant_dbs):
    _mod, client, _audits = pool_engine
    _engines, db = tenant_dbs
    _two_tenants_on_one_pool(client)
    row = db[ACME].query(models.BackupQuota).one()
    row.used_bytes = 40 * GB
    today = datetime.utcnow().strftime("%Y-%m-%d")
    db[ACME].add(
        models.BackupUsageSample(
            day=today,
            peak_bytes=45 * GB,
            last_bytes=40 * GB,
            updated_at=datetime.utcnow(),
        )
    )
    db[ACME].commit()
    usage = {r["tenant_slug"]: r for r in client.get(f"{CP}/backup-usage").json()}
    assert (
        usage["acme"]["used_bytes"] == 40 * GB
        and usage["acme"]["peak_bytes"] == 45 * GB
    )
    assert (
        usage["globex"]["used_bytes"] is None and usage["globex"]["peak_bytes"] is None
    )


def test_a_pool_with_tenants_keeps_its_paths_and_stays(pool_engine):
    _mod, client, _audits = pool_engine
    pool_id, _placed = _two_tenants_on_one_pool(client)
    moved = client.patch(
        f"{CP}/backup-pools/{pool_id}", json={"storage_root": "/srv/x"}
    )
    assert moved.status_code == 409
    resized = client.patch(f"{CP}/backup-pools/{pool_id}", json={"capacity_bytes": 2})
    assert resized.status_code == 200
    removed = client.delete(f"{CP}/backup-pools/{pool_id}")
    assert removed.status_code == 409
    again = client.put(f"{CP}/tenants/{ACME}/backup-storage", json={"pool_id": pool_id})
    assert again.status_code == 409


def test_a_shared_pool_needs_restate_proxy(pool_engine):
    _mod, client, _audits = pool_engine
    resp = client.post(f"{CP}/backup-pools", json=dict(POOL_BODY, transport="nfs"))
    assert resp.status_code == 400 and "restate-proxy" in resp.json()["detail"]


def test_removal_needs_a_recorded_decision(pool_engine):
    mod, client, audits = pool_engine
    _two_tenants_on_one_pool(client)
    assert mod.backup_removal_guard(ACME)  # refused until someone decides
    wrong = client.post(f"{CP}/tenants/{ACME}/backup-removal",
                        json={"choice": "export", "confirm": "globex"})  # fmt: skip
    assert wrong.status_code == 400
    done = client.post(f"{CP}/tenants/{ACME}/backup-removal",
                       json={"choice": "export", "confirm": "acme"})  # fmt: skip
    assert done.status_code == 200 and done.json()["removal"]["choice"] == "export"
    assert mod.backup_removal_guard(ACME) is None
    assert mod.backup_removal_guard(GLOBEX)  # the other tenant is untouched
    assert "Tenant backups: the tenant takes them" in audits


def test_the_real_engine_decides_the_quota_states(pool_engine):
    mod, _client, _audits = pool_engine
    now = datetime(2026, 12, 10)
    assert mod.backup_quota_state(80 * GB, 100 * GB, 90, 7, None, now)["state"] == "ok"
    assert (
        mod.backup_quota_state(95 * GB, 100 * GB, 90, 7, None, now)["state"] == "near"
    )
    over = mod.backup_quota_state(101 * GB, 100 * GB, 90, 7, None, now)
    assert over["state"] == "over" and over["over_since"] == now
    blocked = mod.backup_quota_state(
        101 * GB, 100 * GB, 90, 7, datetime(2026, 12, 1), now
    )
    assert blocked["state"] == "blocked" and mod.backup_capture_blocked(blocked)
    assert not mod.backup_capture_blocked(over)
