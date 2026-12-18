# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every content lifecycle route checks a role (ROADMAP 28.5, "Content
lifecycle roles").

Before, the environment, content-view, version, diff, binding, audit and
federation-subscription routes checked only for a login.  The routes are read
from the application, never a hand list, so a new content lifecycle route
without a role fails here:

  * every route names View or Manage Content Lifecycle, unless it is one of
    the routes that run a plan on a host and check a package role in their
    body (publish, promote, rollback, serving) or the air-gap media export;
  * a user holding every role EXCEPT the route's own gets 403 naming it;
  * a user holding ONLY the route's role gets past the check (402 without the
    engine -- never 403 or 401).
"""

# pylint: disable=redefined-outer-name,unused-argument

import re
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi.routing import APIRoute

from backend.main import app
from backend.security.roles import SecurityRoles, UserRoleCache

PREFIX = "/api/v1/content-lifecycle/"
_CV = PREFIX + "content-views/{cv_id}"
# These run a plan on a host and check a package role in the handler
# (tests/api/test_content_lifecycle_serving.py covers each refusal).
PACKAGE_ROLE_ROUTES = {
    _CV + "/publish",
    _CV + "/promote",
    _CV + "/rollback",
    _CV + "/serve",
    _CV + "/repoint",
    _CV + "/repoint-snaps",
    _CV + "/repoint-images",
}
# Air-gap routes (tests/api/test_airgap_roles.py).
AIRGAP_ROUTES = {_CV + "/versions/{version}/export", _CV + "/exports"}
CLM_ROLES = {
    SecurityRoles.VIEW_CONTENT_LIFECYCLE,
    SecurityRoles.MANAGE_CONTENT_LIFECYCLE,
}
# 18 route-methods on 2026-12-17.
MIN_GATED = 18


def _role_of(route: APIRoute):
    for dep in route.dependencies:
        role = getattr(dep.dependency, "content_lifecycle_role", None)
        if role is not None:
            return role
    return None


def _clm_routes():
    return [
        r
        for r in app.routes
        if isinstance(r, APIRoute)
        and r.path.startswith(PREFIX)
        and r.path not in AIRGAP_ROUTES
    ]


def _gated():
    """[(method, path, role)] for every gated content lifecycle route."""
    found = []
    for route in _clm_routes():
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


def _call(client, headers, method, path):
    body = {} if method in ("POST", "PUT") else None
    return client.request(method, _url(path), headers=headers, json=body)


def test_every_route_checks_a_role():
    routes = _clm_routes()
    missing = sorted(
        f"{sorted(r.methods)} {r.path}"
        for r in routes
        if r.path not in PACKAGE_ROLE_ROUTES and _role_of(r) is None
    )
    assert not missing, f"content lifecycle routes without a role: {missing}"
    assert len(GATED) >= MIN_GATED
    assert {role for _m, _p, role in GATED} == CLM_ROLES


def test_package_role_routes_still_exist():
    assert PACKAGE_ROLE_ROUTES <= {r.path for r in _clm_routes()}


def test_reads_need_view_and_changes_need_manage():
    for method, path, role in GATED:
        # Computing a diff queues a read-only plan: a read.
        is_read = method == "GET" or path.endswith("/diff")
        want = (
            SecurityRoles.VIEW_CONTENT_LIFECYCLE
            if is_read
            else SecurityRoles.MANAGE_CONTENT_LIFECYCLE
        )
        assert role == want, f"{method} {path}"


@pytest.mark.parametrize(
    "method,path,role", GATED, ids=[f"{m} {p}" for m, p, _r in GATED]
)
def test_without_the_role_is_403(client, auth_headers, method, path, role):
    with _holding(set(SecurityRoles) - {role}):
        response = _call(client, auth_headers, method, path)
    assert response.status_code == 403, response.text
    assert role.value in response.json()["detail"]


@pytest.mark.parametrize(
    "method,path,role", GATED, ids=[f"{m} {p}" for m, p, _r in GATED]
)
def test_with_only_the_role_passes_the_check(client, auth_headers, method, path, role):
    with _holding({role}):
        response = _call(client, auth_headers, method, path)
    assert response.status_code not in (401, 403), response.text


def test_view_cannot_create_an_environment(client, auth_headers):
    with _holding({SecurityRoles.VIEW_CONTENT_LIFECYCLE}):
        response = client.post(
            PREFIX + "environments", headers=auth_headers, json={"name": "Dev"}
        )
    assert response.status_code == 403
    assert SecurityRoles.MANAGE_CONTENT_LIFECYCLE.value in response.json()["detail"]
