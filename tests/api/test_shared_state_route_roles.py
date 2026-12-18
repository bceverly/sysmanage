# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Routes that change shared state check a role (ROADMAP 28.5, "Role checks on
remaining shared-state routes").

Found by walking every POST/PUT/PATCH/DELETE route of the application for
one that checks a login but no role (2026-12-17).  These checked only for a
login, so any signed-in operator could store or delete secrets, start, stop,
seal or unseal the vault, add an identity provider or map its groups to
roles, mint registration keys, add a pre-approved host, reject a host or
revoke its certificate, attach a host to Graylog, clear the Ubuntu Pro master
key, replace another user's picture, or run the automatic update driver.
Each now names its role through ``backend.api.role_required``; the routes
are read from the application:

  * every route below names the role in the table;
  * a user holding every role EXCEPT that one gets 403 naming it;
  * a user holding ONLY that one gets past the check (never 401 or 403).
"""

# pylint: disable=redefined-outer-name,unused-argument

import re
import uuid
from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi.routing import APIRoute

from backend.api import access_groups, dynamic_secrets
from backend.main import app
from backend.security.roles import SecurityRoles, UserRoleCache

R = SecurityRoles
_CONFIG = ("push", "logging", "server", "websocket", "acknowledge")
_SERVER_SETTINGS = (
    ("PUT", "/api/v1/settings"),
    ("PUT", "/api/v1/server-role"),
    ("PUT", "/api/v1/federation-role"),
    ("PUT", "/api/v1/agent-certificates"),
    ("POST", "/api/v1/federation/trusted-peers"),
    ("DELETE", "/api/v1/federation/trusted-peers/{name}"),
    ("POST", "/api/v1/email/test"),
)
_MIRROR = "/api/v1/mirror-repositories"
_MIRRORS = (
    ("POST", _MIRROR),
    ("PUT", _MIRROR + "/{mirror_id}"),
    ("DELETE", _MIRROR + "/{mirror_id}"),
    ("POST", _MIRROR + "/{mirror_id}/sync"),
    ("POST", _MIRROR + "/{mirror_id}/snapshot"),
    ("POST", _MIRROR + "/{mirror_id}/restore/{snapshot_id}"),
    ("POST", _MIRROR + "/tick"),
    ("POST", _MIRROR + "/{mirror_id}/capture-snaps"),
    ("POST", _MIRROR + "/{mirror_id}/snaps"),
    ("DELETE", _MIRROR + "/{mirror_id}/snaps/{snap_content_id}"),
    ("POST", _MIRROR + "/{mirror_id}/capture-images"),
    ("POST", _MIRROR + "/{mirror_id}/images"),
    ("DELETE", _MIRROR + "/{mirror_id}/images/{image_content_id}"),
    ("POST", _MIRROR + "/setup-install/{host_id}"),
    ("POST", _MIRROR + "/setup-status/{host_id}/refresh"),
    ("POST", "/api/v1/mirror-platform-configs"),
    ("PUT", "/api/v1/mirror-platform-configs/{cfg_id}"),
    ("DELETE", "/api/v1/mirror-platform-configs/{cfg_id}"),
    ("PUT", "/api/v1/settings/mirror"),
    ("PUT", "/api/v1/host-defaults/mirrors/{platform}/{version_key}/{os_family}"),
)
_PACKAGE_PROFILES = (
    ("POST", "/api/v1/package-profiles"),
    ("PUT", "/api/v1/package-profiles/{profile_id}"),
    ("DELETE", "/api/v1/package-profiles/{profile_id}"),
    ("POST", "/api/v1/package-profiles/{profile_id}/scan/{host_id}"),
    ("POST", "/api/v1/package-profiles/{profile_id}/dispatch/{host_id}"),
)
_REPORTS = (
    ("POST", "/api/v1/report-templates"),
    ("PUT", "/api/v1/report-templates/{template_id}"),
    ("DELETE", "/api/v1/report-templates/{template_id}"),
    ("PUT", "/api/v1/report-branding"),
    ("POST", "/api/v1/report-branding/logo"),
    ("DELETE", "/api/v1/report-branding/logo"),
)
EXPECTED = {
    ("POST", "/api/v1/stored-secrets"): R.ADD_SECRET,
    ("PUT", "/api/v1/stored-secrets/{secret_id}"): R.EDIT_SECRET,
    ("DELETE", "/api/v1/stored-secrets/{secret_id}"): R.DELETE_SECRET,
    ("DELETE", "/api/v1/stored-secrets"): R.DELETE_SECRET,
    ("POST", "/api/v1/openbao/start"): R.START_VAULT,
    ("POST", "/api/v1/openbao/unseal"): R.START_VAULT,
    ("POST", "/api/v1/openbao/stop"): R.STOP_VAULT,
    ("POST", "/api/v1/openbao/seal"): R.STOP_VAULT,
    ("POST", "/api/v1/idp-providers"): R.EDIT_USER_SECURITY_ROLES,
    ("PUT", "/api/v1/idp-providers/{provider_id}"): R.EDIT_USER_SECURITY_ROLES,
    ("DELETE", "/api/v1/idp-providers/{provider_id}"): R.EDIT_USER_SECURITY_ROLES,
    (
        "POST",
        "/api/idp-providers/{provider_id}/role-mappings",
    ): R.EDIT_USER_SECURITY_ROLES,
    (
        "DELETE",
        "/api/idp-providers/{provider_id}/role-mappings/{mapping_id}",
    ): R.EDIT_USER_SECURITY_ROLES,
    ("PUT", "/api/v1/settings/idp"): R.EDIT_USER_SECURITY_ROLES,
    ("POST", "/api/v1/registration-keys"): R.APPROVE_HOST_REGISTRATION,
    ("DELETE", "/api/v1/registration-keys/{key_id}"): R.APPROVE_HOST_REGISTRATION,
    (
        "POST",
        "/api/v1/registration-keys/{key_id}/revoke",
    ): R.APPROVE_HOST_REGISTRATION,
    ("PUT", "/api/v1/host/{host_id}/reject"): R.APPROVE_HOST_REGISTRATION,
    ("POST", "/api/certificates/revoke/{host_id}"): R.APPROVE_HOST_REGISTRATION,
    ("POST", "/api/v1/host"): R.APPROVE_HOST_REGISTRATION,
    ("PUT", "/api/v1/host/{host_id}"): R.EDIT_HOST_HOSTNAME,
    (
        "POST",
        "/api/v1/host/{host_id}/attach_to_graylog",
    ): R.CONNECT_HOST_TO_GRAYLOG,
    ("DELETE", "/api/v1/ubuntu-pro/master-key"): R.CHANGE_UBUNTU_PRO_MASTER_KEY,
    ("POST", "/api/v1/user/{user_id}/image"): R.EDIT_USER,
    ("DELETE", "/api/v1/user/{user_id}/image"): R.EDIT_USER,
    ("POST", "/api/v1/host/{host_id}/children"): R.CREATE_CHILD_HOST,
    ("POST", "/api/v1/upgrade-profiles/tick"): R.APPLY_SOFTWARE_UPDATE,
    # The second sweep (2026-12-17): seven new roles (q154sharedroles) and
    # four existing ones.
    ("POST", "/api/v1/broadcast"): R.SEND_BROADCAST,
    **{("POST", f"/api/v1/config/{p}"): R.MANAGE_AGENT_CONFIGURATION for p in _CONFIG},
    **{key: R.MANAGE_SERVER_SETTINGS for key in _SERVER_SETTINGS},
    ("POST", "/api/v1/provisioning/bundle"): R.APPROVE_HOST_REGISTRATION,
    ("POST", "/api/v1/access-groups"): R.APPROVE_HOST_REGISTRATION,
    ("PUT", "/api/v1/access-groups/{group_id}"): R.APPROVE_HOST_REGISTRATION,
    ("DELETE", "/api/v1/access-groups/{group_id}"): R.APPROVE_HOST_REGISTRATION,
    **{key: R.MANAGE_REPOSITORY_MIRRORS for key in _MIRRORS},
    **{key: R.MANAGE_PACKAGE_PROFILES for key in _PACKAGE_PROFILES},
    **{key: R.MANAGE_REPORT_TEMPLATES for key in _REPORTS},
    ("POST", "/api/v1/dynamic-secrets/issue"): R.MANAGE_DYNAMIC_SECRETS,
    (
        "POST",
        "/api/v1/dynamic-secrets/leases/{lease_id}/revoke",
    ): R.MANAGE_DYNAMIC_SECRETS,
    ("POST", "/api/v1/dynamic-secrets/reconcile"): R.MANAGE_DYNAMIC_SECRETS,
    ("DELETE", "/api/v1/diagnostic/{diagnostic_id}"): R.VIEW_HOST_DETAILS,
    (
        "DELETE",
        "/api/v1/packages/installation-history/{request_id}",
    ): R.ADD_PACKAGE,
}
CASES = sorted((m, p, r) for (m, p), r in EXPECTED.items())


def _role_of(route: APIRoute):
    for dep in route.dependencies:
        role = getattr(dep.dependency, "required_role", None)
        if role is not None:
            return role
    return None


def _found():
    """{(method, path): role} for every route that names one."""
    found = {}
    for route in app.routes:
        if isinstance(route, APIRoute) and _role_of(route) is not None:
            for method in route.methods - {"HEAD", "OPTIONS"}:
                found[(method, route.path)] = _role_of(route)
    return found


def _url(path: str) -> str:
    # The diagnostic report table is not in the tests/api schema: a malformed
    # id answers 422 after the role check, before any query.
    path = path.replace("{diagnostic_id}", "not-a-uuid")
    return re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)


@contextmanager
def _holding(roles):
    names = {role.value for role in roles}

    def load(_db, user_id):
        return UserRoleCache(user_id, names)

    # Nothing here may start, stop, seal or unseal a real vault.
    quiet = {"success": False}
    with patch("backend.security.roles.load_user_roles", load), patch(
        "backend.api.openbao.start_openbao", return_value=quiet
    ), patch("backend.api.openbao.stop_openbao", return_value=quiet), patch(
        "backend.api.openbao.seal_openbao", return_value=quiet
    ), patch(
        "backend.api.openbao.unseal_openbao", return_value=quiet
    ):
        yield


@pytest.fixture(autouse=True)
def _licensed_registration_keys():
    """The registration-key and dynamic-secret routers' license gates run
    before the route's own dependencies; stand them down so the role check is
    what answers."""
    # pylint: disable=protected-access
    gates = (
        access_groups._FEDERATION_GATE.dependency,
        dynamic_secrets._SECRETS_GATE.dependency,
    )
    for gate in gates:
        app.dependency_overrides[gate] = lambda: None
    yield
    for gate in gates:
        app.dependency_overrides.pop(gate, None)


def _call(client, headers, method, path):
    body = {} if method in ("POST", "PUT") else None
    return client.request(method, _url(path), headers=headers, json=body)


def test_every_route_names_its_role():
    found = _found()
    wrong = {
        key: (found.get(key), role)
        for key, role in EXPECTED.items()
        if found.get(key) != role
    }
    assert not wrong, f"(found, expected) role per route: {wrong}"


@pytest.mark.parametrize(
    "method,path,role", CASES, ids=[f"{m} {p}" for m, p, _ in CASES]
)
def test_without_the_role_is_403(client, auth_headers, method, path, role):
    with _holding(set(SecurityRoles) - {role}):
        response = _call(client, auth_headers, method, path)
    assert response.status_code == 403, response.text
    assert role.value in response.json()["detail"]


@pytest.mark.parametrize(
    "method,path,role", CASES, ids=[f"{m} {p}" for m, p, _ in CASES]
)
def test_with_only_the_role_passes_the_check(client, auth_headers, method, path, role):
    with _holding({role}):
        response = _call(client, auth_headers, method, path)
    assert response.status_code not in (401, 403), response.text


GONE = (
    ("POST", "/api/v1/host/{host_id}/update-hardware"),
    ("POST", "/api/v1/updates/report/{host_id}"),
    ("POST", "/api/v1/packages/installation-complete"),
)


@pytest.mark.parametrize("method,path", GONE, ids=[f"{m} {p}" for m, p in GONE])
def test_agent_data_writes_any_login_could_make_are_gone(method, path):
    """Agents send hardware, available updates and installation results over
    the WebSocket; these HTTP copies took any login and had no caller."""
    for prefix in ("/api/v1", "/api"):
        legacy = path.replace("/api/v1", prefix, 1)
        assert not any(
            isinstance(route, APIRoute)
            and route.path == legacy
            and method in route.methods
            for route in app.routes
        ), f"{method} {legacy} is still routed"
