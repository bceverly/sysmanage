# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Tests for the ``/api/v1/server-info`` endpoint introduced in Phase 11.

Covers:
  * default (``standard``) role -- chip-hide path
  * collector role with engine loaded -- healthy path
  * repository role without engine -- degraded path
  * shape stability of the response (frontend depends on these keys)

Before sign-in the endpoint answers with the product name only (28.5,
2026-12-18); the role, version, edition and engines need a token.
"""

# pylint: disable=missing-function-docstring,missing-class-docstring


from contextlib import contextmanager
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.api import server_info as server_info_module


@contextmanager
def _override_loaded(modules: dict):
    """Swap the underlying ``_loaded_modules`` dict on the module_loader
    singleton for the duration of one test.  We can't ``patch`` the
    public ``loaded_modules`` property -- it has no setter -- so reach
    in and substitute the storage dict directly."""
    loader = server_info_module.module_loader
    saved = loader._loaded_modules  # pylint: disable=protected-access
    loader._loaded_modules = modules  # pylint: disable=protected-access
    try:
        yield
    finally:
        loader._loaded_modules = saved  # pylint: disable=protected-access


@pytest.fixture
def signed_in():
    """A caller holding a live session: JWTBearer accepts exactly the token
    "live" (the real check reads session rows this mirror does not keep)."""

    async def bearer(_self, request):
        if request.headers.get("authorization") != "Bearer live":
            raise HTTPException(status_code=401, detail="Expired token.")
        return "live"

    with patch("backend.auth.auth_bearer.JWTBearer.__call__", new=bearer):
        yield {"Authorization": "Bearer live"}


def _server_info(client, headers):
    response = client.get("/api/v1/server-info", headers=headers)
    assert response.status_code == 200
    return response.json()


class TestServerInfoShape:
    def test_response_keys_are_stable(self, client, signed_in):
        body = _server_info(client, signed_in)
        assert set(body.keys()) >= {
            "role",
            "version",
            "license_tier",
            "loaded_engines",
            "expected_engine_for_role",
            "role_engine_loaded",
            "federation_role",
            "expected_federation_engine_for_role",
            "federation_engine_loaded",
        }

    def test_loaded_engines_is_a_list(self, client, signed_in):
        body = _server_info(client, signed_in)
        assert isinstance(body["loaded_engines"], list)

    def test_default_role_is_standard(self, client, signed_in):
        body = _server_info(client, signed_in)
        assert body["role"] == "standard"
        assert body["expected_engine_for_role"] is None
        assert body["role_engine_loaded"] is True


class TestServerInfoCollectorRole:
    def test_collector_with_engine_loaded_is_healthy(self, client, signed_in):
        with patch(
            "backend.api.server_info.config_module.get_server_role",
            return_value="collector",
        ), _override_loaded({"airgap_collector_engine": object()}):
            body = _server_info(client, signed_in)
        assert body["role"] == "collector"
        assert body["expected_engine_for_role"] == "airgap_collector_engine"
        assert body["role_engine_loaded"] is True
        assert "airgap_collector_engine" in body["loaded_engines"]

    def test_collector_without_engine_is_degraded(self, client, signed_in):
        # Operator set role: collector but the Pro+ license isn't valid
        # (or the engine .so is missing).  UI flips the chip to red.
        with patch(
            "backend.api.server_info.config_module.get_server_role",
            return_value="collector",
        ), _override_loaded({}):
            body = _server_info(client, signed_in)
        assert body["role"] == "collector"
        assert body["expected_engine_for_role"] == "airgap_collector_engine"
        assert body["role_engine_loaded"] is False


class TestServerInfoRepositoryRole:
    def test_repository_with_engine_loaded_is_healthy(self, client, signed_in):
        with patch(
            "backend.api.server_info.config_module.get_server_role",
            return_value="repository",
        ), _override_loaded({"airgap_repository_engine": object()}):
            body = _server_info(client, signed_in)
        assert body["role"] == "repository"
        assert body["expected_engine_for_role"] == "airgap_repository_engine"
        assert body["role_engine_loaded"] is True


class TestServerInfoFederationRole:
    def test_default_federation_role_is_none(self, client, signed_in):
        body = _server_info(client, signed_in)
        assert body["federation_role"] == "none"
        assert body["expected_federation_engine_for_role"] is None
        assert body["federation_engine_loaded"] is True

    def test_coordinator_with_engine_loaded_is_healthy(self, client, signed_in):
        with patch(
            "backend.api.server_info.config_module.get_federation_role",
            return_value="coordinator",
        ), _override_loaded({"federation_controller_engine": object()}):
            body = _server_info(client, signed_in)
        assert body["federation_role"] == "coordinator"
        assert (
            body["expected_federation_engine_for_role"]
            == "federation_controller_engine"
        )
        assert body["federation_engine_loaded"] is True
        assert "federation_controller_engine" in body["loaded_engines"]

    def test_site_without_engine_is_degraded(self, client, signed_in):
        # Operator set the federation role to site but the Pro+ engine isn't
        # loaded (stale module cache, missing build, or license problem) --
        # the UI flips the federation chip to red.
        with patch(
            "backend.api.server_info.config_module.get_federation_role",
            return_value="site",
        ), _override_loaded({}):
            body = _server_info(client, signed_in)
        assert body["federation_role"] == "site"
        assert body["expected_federation_engine_for_role"] == "federation_site_engine"
        assert body["federation_engine_loaded"] is False


class TestServerInfoUnauthenticated:
    def test_without_a_token_only_the_product_is_told(self, client):
        response = client.get("/api/v1/server-info")
        assert response.status_code == 200
        assert response.json() == {"product": "SysManage"}

    def test_a_bad_token_is_treated_as_no_token(self, client, signed_in):
        response = client.get(
            "/api/v1/server-info", headers={"Authorization": "Bearer expired"}
        )
        assert response.status_code == 200
        assert response.json() == {"product": "SysManage"}

    def test_a_signed_in_caller_gets_the_product_too(self, client, signed_in):
        assert _server_info(client, signed_in)["product"] == "SysManage"
