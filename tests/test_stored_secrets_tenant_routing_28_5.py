# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Stored secrets live in the active tenant's database (ROADMAP 28.5).

Found in the 28.5 OpenBAO lab proof (2026-12-18): /api/v1/stored-secrets read
and wrote the server-global database, so with multi-tenancy a tenant's
administrator listed and read every other tenant's stored secrets.  Every
route now takes the tenant session (``get_tenant_db``), never ``get_db``.
"""

import uuid
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api.secrets import crud, deployment
from backend.auth.auth_bearer import get_current_user
from backend.persistence.db import get_db
from backend.persistence.models.secret import Secret
from backend.persistence.partitions import get_tenant_db

BASE = "/api/v1/stored-secrets"


def _engine():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Secret.__table__.create(engine)
    return engine


def _session_dep(factory):
    def _dep():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    return _dep


def _row(factory, name):
    session = factory()
    row = Secret(
        id=uuid.uuid4(),
        name=name,
        secret_type="api_keys",
        secret_subtype="github",
        vault_path=f"secret/data/secrets/api/github/{uuid.uuid4()}",
        vault_token="ref-x",
        created_by="a@example.com",
        updated_by="a@example.com",
    )
    session.add(row)
    session.commit()
    row_id = str(row.id)
    session.close()
    return row_id


def _stored(factory, row_id):
    """The Secret row ``row_id`` in that database, or None (session closed)."""
    session = factory()
    try:
        return session.get(Secret, uuid.UUID(row_id))
    finally:
        session.close()


class FakeVault:
    stored = {}

    def store_secret(self, secret_name, secret_data, secret_type, secret_subtype):
        path = f"secret/data/secrets/api/github/{uuid.uuid4()}"
        FakeVault.stored[path] = secret_data
        return {"vault_path": path, "vault_token": "ref-new", "version": 1}

    def retrieve_secret(self, vault_path, vault_token=None):
        return {"content": FakeVault.stored.get(vault_path, "from-vault")}

    def delete_secret(self, vault_path, vault_token=None):
        return True


@pytest.fixture
def world():
    tenant_engine, global_engine = _engine(), _engine()
    tenant = sessionmaker(bind=tenant_engine, expire_on_commit=False)
    server = sessionmaker(bind=global_engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(crud.router, prefix=BASE)
    app.dependency_overrides[get_tenant_db] = _session_dep(tenant)
    app.dependency_overrides[get_db] = _session_dep(server)
    app.dependency_overrides[get_current_user] = lambda: "a@example.com"
    for route in crud.router.routes:
        for dep in route.dependant.dependencies:
            if dep.call not in (get_tenant_db, get_db, get_current_user):
                app.dependency_overrides[dep.call] = lambda: None
    with patch.object(
        crud.module_loader, "get_module", return_value=MagicMock()
    ), patch.object(crud, "VaultService", FakeVault):
        yield TestClient(app), tenant, server
    tenant_engine.dispose()
    global_engine.dispose()


def _route_deps(router):
    for route in router.routes:
        for dep in route.dependant.dependencies:
            yield route.path, dep.call


@pytest.mark.parametrize("router", [crud.router, deployment.router])
def test_no_route_takes_the_server_global_session(router):
    calls = list(_route_deps(router))
    assert calls, "the router has routes"
    assert all(call is not get_db for _path, call in calls)
    assert any(call is get_tenant_db for _path, call in calls)


def test_list_shows_only_the_tenant_database(world):
    client, tenant, server = world
    mine = _row(tenant, "mine")
    _row(server, "another tenant's")
    listed = client.get(BASE).json()
    assert [s["id"] for s in listed] == [mine]


def test_another_databases_secret_is_not_found(world):
    client, _tenant, server = world
    foreign = _row(server, "another tenant's")
    answers = [
        client.get(f"{BASE}/{foreign}"),
        client.get(f"{BASE}/{foreign}/content"),
        client.put(f"{BASE}/{foreign}", json={"name": "x"}),
        client.delete(f"{BASE}/{foreign}"),
    ]
    assert [answer.status_code for answer in answers] == [404] * 4
    row = _stored(server, foreign)
    assert row is not None


def test_an_id_that_is_not_a_uuid_is_not_found(world):
    client, _tenant, _server = world
    assert client.get(f"{BASE}/not-a-uuid").status_code == 404
    assert client.get(f"{BASE}/not-a-uuid/content").status_code == 404


def test_bulk_delete_touches_only_the_tenant_database(world):
    client, tenant, server = world
    mine, foreign = _row(tenant, "mine"), _row(server, "another tenant's")
    gone = client.request("DELETE", BASE, json=[mine, foreign, "junk"])
    assert gone.status_code == 200, gone.text
    row = _stored(tenant, mine)
    assert row is None
    row = _stored(server, foreign)
    assert row is not None


def test_create_writes_the_tenant_database(world):
    client, tenant, server = world
    created = client.post(
        BASE,
        json={
            "name": "k",
            "secret_type": "api_keys",
            "secret_subtype": "github",
            "content": "v",
        },
    )
    assert created.status_code == 200, created.text
    new_id = created.json()["id"]
    row = _stored(tenant, new_id)
    assert row is not None
    row = _stored(server, new_id)
    assert row is None
    assert client.get(f"{BASE}/{new_id}/content").json()["content"] == "v"
