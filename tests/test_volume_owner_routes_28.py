# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The volume owner password API (2026-12-20): role-gated, audited without
the secret, and never answering with the password."""

# pylint: disable=redefined-outer-name

import json
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api.updates import volume_owner_routes as routes
from backend.auth.auth_bearer import JWTBearer, get_current_user
from backend.persistence import models
from backend.persistence.db import Base
from backend.security.roles import SecurityRoles
from backend.startup.exception_handlers import register_exception_handlers
from backend.services import volume_owner_credentials as credentials

from tests.test_volume_owner_28 import HOST_KEY, FakeVault, _cert

PASSWORD = "Sup3r-secret-volume-owner"  # nosec B105  # a test value
BASE = "/api/v1/updates/hosts"


class User(SimpleNamespace):
    def has_role(self, role):
        return role in self.roles


async def _fake_bearer(self, request: Request):  # pylint: disable=unused-argument
    return "token"


ALL = {SecurityRoles.VIEW_HOST_DETAILS, SecurityRoles.MANAGE_VOLUME_OWNER_PASSWORDS}


@pytest.fixture
def setup():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    session = factory()
    mac = models.Host(
        id=uuid.uuid4(), fqdn="mac.example", active=True, platform="macOS",
        machine_architecture="arm64", client_certificate=_cert(HOST_KEY),
    )  # fmt: skip
    linux = models.Host(
        id=uuid.uuid4(), fqdn="linux.example", active=True, platform="Linux",
        machine_architecture="x86_64",
    )  # fmt: skip
    session.add_all([mac, linux])
    session.commit()
    ids = (str(mac.id), str(linux.id))
    session.close()

    app = FastAPI()
    app.include_router(routes.router, prefix="/api/v1/updates")
    # The server's own 422 handler (it never echoes submitted values, 28.5).
    register_exception_handlers(app, [])
    app.dependency_overrides[get_current_user] = lambda: "op@example.com"
    user = User(id=uuid.uuid4(), roles=set(ALL))
    vault = FakeVault()
    with patch.object(
        routes, "request_sessionmaker", return_value=factory
    ), patch.object(routes, "load_user_on_main", return_value=user), patch.object(
        credentials, "_vault", lambda vault_=None: vault
    ), patch.object(
        routes.AuditService, "log"
    ) as audit, patch.object(
        JWTBearer, "__call__", new=_fake_bearer
    ):
        yield SimpleNamespace(
            client=TestClient(app), user=user, vault=vault, audit=audit,
            mac=ids[0], linux=ids[1], factory=factory,
        )  # fmt: skip
    engine.dispose()


def _put(env, host=None, password=None, username="admin"):
    password = PASSWORD if password is None else password
    return env.client.put(
        f"{BASE}/{host or env.mac}/volume-owner",
        json={"username": username, "password": password},
    )


def test_set_read_replace_remove_never_answer_with_the_password(setup):
    env = setup
    empty = env.client.get(f"{BASE}/{env.mac}/volume-owner").json()
    assert empty == {"set": False, "needed": True, "key_problem": None}

    answers = [_put(env), env.client.get(f"{BASE}/{env.mac}/volume-owner"),
               _put(env, password="An0ther-one"),
               env.client.delete(f"{BASE}/{env.mac}/volume-owner")]  # fmt: skip
    for answer in answers:
        assert answer.status_code == 200, answer.text
        assert PASSWORD not in answer.text and "An0ther-one" not in answer.text
        assert "secret/" not in answer.text  # nor where OpenBAO keeps it
    assert answers[1].json()["set"] is True
    assert answers[1].json()["username"] == "admin"
    assert answers[1].json()["set_by"] == "op@example.com"
    assert answers[3].json()["set"] is False
    # Replaced and removed entries were deleted from OpenBAO.
    assert len(env.vault.deleted) == 2 and not env.vault.entries


def test_every_change_is_audited_without_the_secret(setup):
    env = setup
    _put(env)
    _put(env, password="An0ther-one")
    env.client.delete(f"{BASE}/{env.mac}/volume-owner")
    assert env.audit.call_count == 3
    text = repr(env.audit.call_args_list)
    assert PASSWORD not in text and "An0ther-one" not in text
    descriptions = [call.kwargs["description"] for call in env.audit.call_args_list]
    assert descriptions[0].startswith("Set the volume owner password")
    assert descriptions[1].startswith("Replaced the volume owner password")
    assert descriptions[2].startswith("Removed the volume owner password")


@pytest.mark.parametrize("method", ["put", "delete"])
def test_changes_need_the_role(setup, method):
    env = setup
    env.user.roles = {SecurityRoles.VIEW_HOST_DETAILS}
    if method == "put":
        answer = _put(env)
    else:
        answer = env.client.delete(f"{BASE}/{env.mac}/volume-owner")
    assert answer.status_code == 403
    assert "Manage Volume Owner Passwords" in answer.text
    assert not env.vault.entries
    env.audit.assert_not_called()


def test_reading_needs_view_host_details(setup):
    env = setup
    env.user.roles = {SecurityRoles.MANAGE_VOLUME_OWNER_PASSWORDS}
    assert env.client.get(f"{BASE}/{env.mac}/volume-owner").status_code == 403


def test_a_refused_value_is_not_echoed(setup):
    env = setup
    answer = _put(env, password="bad\nline")
    assert answer.status_code == 422
    assert "bad" not in json.dumps(answer.json())
    answer = _put(env, password="x" * 2000)
    assert answer.status_code == 422 and "x" * 50 not in answer.text


def test_only_apple_silicon_macs_and_known_hosts(setup):
    env = setup
    assert _put(env, host=env.linux).status_code == 409
    assert _put(env, host=str(uuid.uuid4())).status_code == 404
    assert _put(env, host="not-a-uuid").status_code == 404
    removed = env.client.delete(f"{BASE}/{env.mac}/volume-owner")
    assert removed.status_code == 404
