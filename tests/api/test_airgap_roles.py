# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every air-gap route checks its air-gap role (ROADMAP 28.5, "Air-gap roles").

Before, every air-gap route (keys, bundles, collection schedules, collector
runs, import device, ingest, compliance buckets, agent mirrors and the
content-view media export) checked only for a login.  The routes are read
from the application, never a hand list, so a new air-gap route without a role
fails here:

  * every air-gap route but the two signed-download-token routes names a role;
  * a user holding every role EXCEPT the route's own gets 403 naming it;
  * a user holding ONLY the route's role gets past the check (402 without an
    engine, 404 for an id that is not there, 422 for an empty body -- never
    403), and real reads and writes succeed.
"""

# pylint: disable=redefined-outer-name,unused-argument

import re
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi.routing import APIRoute

from backend.main import app
from backend.persistence import models
from backend.security.roles import SecurityRoles, UserRoleCache

AIRGAP_PREFIXES = ("/api/v1/airgap/", "/api/v1/airgap-bundles")
CONTENT_VIEW_EXPORTS = (
    "/api/v1/content-lifecycle/content-views/{cv_id}/versions/{version}/export",
    "/api/v1/content-lifecycle/content-views/{cv_id}/exports",
)
# A browser follows these links without a header: each is authorized by a
# short-lived token naming one bundle or run, minted only by a route that
# checks the role.
TOKEN_ROUTES = {
    "/api/v1/airgap-bundles/{bundle_id}/download-stream",
    "/api/v1/airgap/collector/runs/{run_id}/iso-download",
}
AIRGAP_ROLES = {
    SecurityRoles.VIEW_AIRGAP,
    SecurityRoles.MANAGE_AIRGAP_COLLECTION,
    SecurityRoles.MANAGE_AIRGAP_REPOSITORY,
}
# 39 air-gap routes + 2 content-view export routes on 2026-12-17.
MIN_GATED = 41


def _is_airgap(path: str) -> bool:
    return path.startswith(AIRGAP_PREFIXES) or path in CONTENT_VIEW_EXPORTS


def _role_of(route: APIRoute):
    for dep in route.dependencies:
        role = getattr(dep.dependency, "airgap_role", None)
        if role is not None:
            return role
    return None


def _airgap_routes():
    return [r for r in app.routes if isinstance(r, APIRoute) and _is_airgap(r.path)]


def _gated():
    """[(method, path, role)] for every gated air-gap route."""
    found = []
    for route in _airgap_routes():
        role = _role_of(route)
        if role is None:
            continue
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            found.append((method, route.path, role))
    return sorted(found, key=lambda item: (item[1], item[0]))


GATED = _gated()


def _url(path: str) -> str:
    filled = path.replace("{version}", "1")
    return re.sub(r"\{[^}]+\}", str(uuid.uuid4()), filled)


@contextmanager
def _holding(roles):
    names = {role.value for role in roles}

    def load(_db, user_id):
        return UserRoleCache(user_id, names)

    with patch("backend.security.roles.load_user_roles", load):
        yield


@contextmanager
def _quiet_services():
    """Nothing the handlers reach touches this machine's drives or keyring."""
    with patch("backend.api.airgap_devices.airgap_device_service") as devices, patch(
        "backend.api.airgap_devices.server_config_service"
    ) as server_config, patch(
        "backend.api.airgap_keys.airgap_signing_service"
    ) as keys, patch(
        "backend.api.airgap_bundles.airgap_bundle_builder"
    ):
        devices.list_block_devices.return_value = []
        devices.default_device.return_value = None
        devices.probe_device.return_value = {"device": None, "ready": False}
        server_config.get_import_device.return_value = None
        keys.get_collector_public_key_pem.return_value = None
        keys.get_collector_public_key_fingerprint.return_value = None
        keys.list_trusted_collectors.return_value = []
        keys.remove_trusted_collector.return_value = False
        yield keys


@pytest.fixture(autouse=True)
def _ingest_table(test_db):
    """The tests/api schema mirror has no air-gap tables; the ingest-run list
    reads one."""
    models.AirgapIngestionRun.__table__.create(test_db, checkfirst=True)


def _call(client, headers, method, path):
    body = {} if method in ("POST", "PUT") else None
    return client.request(method, _url(path), headers=headers, json=body)


def test_every_airgap_route_checks_an_airgap_role():
    routes = _airgap_routes()
    assert len(routes) >= MIN_GATED - 2, "the air-gap route scan found too little"
    missing = sorted(
        f"{sorted(r.methods)} {r.path}"
        for r in routes
        if r.path not in TOKEN_ROUTES and _role_of(r) is None
    )
    assert not missing, f"air-gap routes without an air-gap role: {missing}"
    assert len(GATED) >= MIN_GATED
    assert {role for _m, _p, role in GATED} == AIRGAP_ROLES


def test_token_routes_keep_their_token():
    paths = {r.path for r in _airgap_routes()}
    assert TOKEN_ROUTES <= paths


@pytest.mark.parametrize(
    "method,path,role", GATED, ids=[f"{m} {p}" for m, p, _r in GATED]
)
def test_without_the_role_is_403(client, auth_headers, method, path, role):
    with _holding(set(SecurityRoles) - {role}), _quiet_services():
        response = _call(client, auth_headers, method, path)
    assert response.status_code == 403, response.text
    assert role.value in response.json()["detail"]


@pytest.mark.parametrize(
    "method,path,role", GATED, ids=[f"{m} {p}" for m, p, _r in GATED]
)
def test_with_only_the_role_passes_the_check(client, auth_headers, method, path, role):
    with _holding({role}), _quiet_services():
        response = _call(client, auth_headers, method, path)
    assert response.status_code != 403, response.text
    assert response.status_code != 401, response.text


def test_view_reads_the_agent_mirrors(client, auth_headers):
    with _holding({SecurityRoles.VIEW_AIRGAP}):
        response = client.get("/api/v1/airgap/agent-mirrors", headers=auth_headers)
    assert response.status_code == 200, response.text
    assert response.json()["mirrors"] == []


def test_view_reads_trusted_keys_but_cannot_remove_one(client, auth_headers):
    with _holding({SecurityRoles.VIEW_AIRGAP}), _quiet_services() as keys:
        listed = client.get("/api/v1/airgap/trusted-collectors", headers=auth_headers)
        removed = client.delete(
            "/api/v1/airgap/trusted-collectors/site-a", headers=auth_headers
        )
    assert listed.status_code == 200, listed.text
    assert listed.json() == {"trusted": []}
    assert removed.status_code == 403
    keys.remove_trusted_collector.assert_not_called()


def test_repository_role_removes_a_trusted_key(client, auth_headers):
    with _holding({SecurityRoles.MANAGE_AIRGAP_REPOSITORY}), _quiet_services() as keys:
        keys.remove_trusted_collector.return_value = True
        response = client.delete(
            "/api/v1/airgap/trusted-collectors/site-a", headers=auth_headers
        )
    assert response.status_code == 204, response.text
    keys.remove_trusted_collector.assert_called_once_with("site-a")


def test_collection_role_cannot_manage_the_repository(client, auth_headers):
    with _holding({SecurityRoles.MANAGE_AIRGAP_COLLECTION}), _quiet_services():
        response = client.post(
            "/api/v1/airgap/repository/ingest-device", headers=auth_headers
        )
    assert response.status_code == 403
    assert SecurityRoles.MANAGE_AIRGAP_REPOSITORY.value in response.json()["detail"]


def test_view_lists_ingest_runs(client, auth_headers):
    with _holding({SecurityRoles.VIEW_AIRGAP}):
        response = client.get(
            "/api/v1/airgap/repository/ingest-runs", headers=auth_headers
        )
    assert response.status_code == 200, response.text
    assert response.json() == {"runs": []}
