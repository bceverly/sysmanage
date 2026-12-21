# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Whether OpenBAO needs attention, for the app-wide banner and the
"secret store unavailable" alert (ROADMAP 28.5, Bryan 2026-12-21).

* not configured: never probed, ``configured`` false, no problem;
* unreachable, sealed (or not initialized), pending deletes: each its own
  problem, in that order;
* the probe and the count are cached, the count per tenant, so one
  tenant never sees another's;
* ``GET /api/v1/openbao/health`` answers only users who may manage OpenBAO;
* the services bundle hands the engine ``secret_store``.
"""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest
import requests

from backend.persistence.tenant_context import tenant_scope
from backend.services import openbao_health as oh

VAULT_ON = {
    "enabled": True,
    "url": "http://bao.example:8200",
    "timeout": 30,
    "verify_ssl": True,
}


@pytest.fixture(autouse=True)
def _fresh_cache():
    oh.reset_cache()
    yield
    oh.reset_cache()


@contextmanager
def _vault(cfg):
    with patch.object(oh.config, "get_vault_config", return_value=cfg):
        yield


def _response(code, body=None):
    response = MagicMock()
    response.status_code = code
    if body is None:
        response.json.side_effect = ValueError("no body")
    else:
        response.json.return_value = body
    return response


class TestStatus:
    def test_not_configured_never_probes(self):
        with _vault({"enabled": False}), patch.object(oh.requests, "get") as get:
            assert oh.status() == {
                "configured": False,
                "reachable": None,
                "sealed": None,
            }
            assert oh.summary() == {"configured": False, "problem": None}
        get.assert_not_called()

    def test_missing_vault_section_is_not_configured(self):
        with patch.object(oh.config, "get_vault_config", side_effect=KeyError):
            assert oh.configured() is False

    def test_active_and_unsealed(self):
        with _vault(VAULT_ON), patch.object(
            oh.requests, "get", return_value=_response(200, {"sealed": False})
        ) as get:
            assert oh.status() == {
                "configured": True,
                "reachable": True,
                "sealed": False,
            }
        url = get.call_args.args[0]
        assert url == "http://bao.example:8200/v1/sys/health"
        # Short timeout whatever vault.timeout says; no token is sent.
        assert get.call_args.kwargs["timeout"] == oh.PROBE_TIMEOUT_SECONDS
        assert "headers" not in get.call_args.kwargs

    def test_sealed_from_the_body(self):
        with _vault(VAULT_ON), patch.object(
            oh.requests, "get", return_value=_response(503, {"sealed": True})
        ):
            assert oh.status()["sealed"] is True

    def test_sealed_from_the_code_without_a_body(self):
        with _vault(VAULT_ON), patch.object(
            oh.requests, "get", return_value=_response(503)
        ):
            health = oh.status()
        assert health["reachable"] is True and health["sealed"] is True

    def test_not_initialized_counts_as_sealed(self):
        with _vault(VAULT_ON), patch.object(
            oh.requests,
            "get",
            return_value=_response(501, {"initialized": False, "sealed": True}),
        ):
            assert oh.status()["sealed"] is True

    def test_standby_is_fine(self):
        with _vault(VAULT_ON), patch.object(
            oh.requests, "get", return_value=_response(429, {"sealed": False})
        ):
            assert oh.status()["sealed"] is False

    def test_connection_error_is_unreachable(self):
        with _vault(VAULT_ON), patch.object(
            oh.requests, "get", side_effect=requests.ConnectionError("down")
        ):
            assert oh.status() == {
                "configured": True,
                "reachable": False,
                "sealed": None,
            }

    def test_server_error_is_unreachable(self):
        with _vault(VAULT_ON), patch.object(
            oh.requests, "get", return_value=_response(500)
        ):
            assert oh.status()["reachable"] is False

    def test_unexpected_error_is_unreachable(self):
        with _vault(VAULT_ON), patch.object(oh, "_probe", side_effect=RuntimeError):
            assert oh.status()["reachable"] is False

    def test_bad_timeout_setting_uses_the_default(self):
        cfg = dict(VAULT_ON, timeout="soon")
        with _vault(cfg), patch.object(
            oh.requests, "get", return_value=_response(200, {"sealed": False})
        ) as get:
            oh.status()
        assert get.call_args.kwargs["timeout"] == oh.PROBE_TIMEOUT_SECONDS

    def test_probe_is_cached(self):
        with _vault(VAULT_ON), patch.object(
            oh.requests, "get", return_value=_response(200, {"sealed": False})
        ) as get:
            oh.status(now=1000.0)
            oh.status(now=1000.0 + oh.CACHE_SECONDS - 1)
            assert get.call_count == 1
            oh.status(now=1000.0 + oh.CACHE_SECONDS)
            assert get.call_count == 2


class TestSummary:
    def _summary(self, code, body, pending, now=None):
        with _vault(VAULT_ON), patch.object(
            oh.requests, "get", return_value=_response(code, body)
        ), patch(
            "backend.services.automation_secret_deletes.pending_count",
            return_value=pending,
        ), patch.object(
            oh, "affected_features", return_value=["stored_secrets"]
        ):
            return oh.summary(now)

    def test_healthy_has_no_problem(self):
        result = self._summary(200, {"sealed": False}, 0)
        assert result["problem"] is None
        assert result["configured"] is True
        assert result["affected"] == ["stored_secrets"]

    def test_pending_deletes_alone(self):
        result = self._summary(200, {"sealed": False}, 4)
        assert result["problem"] == "pending_deletes"
        assert result["pending_secret_deletes"] == 4

    def test_sealed_wins_over_pending(self):
        assert self._summary(503, {"sealed": True}, 4)["problem"] == "sealed"

    def test_unreachable_wins_over_everything(self):
        with _vault(VAULT_ON), patch.object(
            oh.requests, "get", side_effect=requests.Timeout()
        ), patch(
            "backend.services.automation_secret_deletes.pending_count",
            return_value=2,
        ):
            assert oh.summary()["problem"] == "unreachable"

    def test_unknown_count_is_no_problem(self):
        assert self._summary(200, {"sealed": False}, None)["problem"] is None


class TestPendingPerTenant:
    def test_each_tenant_gets_its_own_count(self):
        counts = {"t-a": 3, "t-b": 0}

        def count():
            # pylint: disable=import-outside-toplevel
            from backend.persistence.tenant_context import get_active_tenant

            return counts[get_active_tenant()]

        with patch(
            "backend.services.automation_secret_deletes.pending_count",
            side_effect=count,
        ):
            with tenant_scope("t-a"):
                assert oh.pending_deletes(now=10.0) == 3
            with tenant_scope("t-b"):
                assert oh.pending_deletes(now=10.0) == 0
            # Cached per tenant: a changed count shows after the cache time.
            counts["t-a"] = 7
            with tenant_scope("t-a"):
                assert oh.pending_deletes(now=11.0) == 3
                assert oh.pending_deletes(now=10.0 + oh.CACHE_SECONDS) == 7
            with tenant_scope("t-b"):
                assert oh.pending_deletes(now=11.0) == 0

    def test_cache_stays_bounded(self):
        with patch(
            "backend.services.automation_secret_deletes.pending_count",
            return_value=1,
        ), patch.object(oh, "_PENDING_CACHE_LIMIT", 2):
            for tenant in ("a", "b", "c"):
                with tenant_scope(tenant):
                    oh.pending_deletes(now=1.0)
            assert len(oh._PENDING) <= 2


class TestAffected:
    def test_licensed_features_only(self):
        def has_module(module):
            return module.value == "automation_engine"

        with patch(
            "backend.licensing.license_service.license_service.has_module",
            side_effect=has_module,
        ):
            found = oh.affected_features()
        assert "automation_secrets" in found
        assert "dynamic_secrets" not in found
        assert found[0] == "stored_secrets"
        assert "volume_owner_passwords" in found

    def test_license_error_leaves_the_feature_out(self):
        with patch(
            "backend.licensing.license_service.license_service.has_module",
            side_effect=RuntimeError,
        ):
            found = oh.affected_features()
        assert "automation_secrets" not in found
        assert "backup_keys" in found


class TestEndpoint:
    URL = "/api/v1/openbao/health"

    def test_answers_a_user_who_may_manage_openbao(self, client, auth_headers):
        with patch.object(
            oh, "summary", return_value={"configured": True, "problem": "sealed"}
        ):
            response = client.get(self.URL, headers=auth_headers)
        assert response.status_code == 200
        assert response.json() == {"configured": True, "problem": "sealed"}

    def test_not_configured(self, client, auth_headers):
        with _vault({"enabled": False}):
            response = client.get(self.URL, headers=auth_headers)
        assert response.status_code == 200
        assert response.json() == {"configured": False, "problem": None}

    @pytest.mark.parametrize("held", [(), ("Start Vault",), ("Stop Vault",)])
    def test_refuses_without_a_vault_role(self, client, auth_headers, held):
        # pylint: disable=import-outside-toplevel
        from backend.auth.auth_bearer import require_authenticated_user

        class User:
            def has_any_role(self, roles):
                return any(role.value in held for role in roles)

        client.app.dependency_overrides[require_authenticated_user] = User
        try:
            with patch.object(
                oh, "summary", return_value={"configured": True, "problem": None}
            ) as summary:
                response = client.get(self.URL, headers=auth_headers)
        finally:
            client.app.dependency_overrides.pop(require_authenticated_user, None)
        if held:
            assert response.status_code == 200
        else:
            assert response.status_code == 403
            summary.assert_not_called()

    def test_status_endpoint_is_unchanged(self, client, auth_headers):
        """The card's endpoint still answers any signed-in user, with what
        it said before (the banner's field is on the new endpoint)."""
        with patch(
            "backend.api.openbao.get_openbao_status",
            return_value={"running": True, "status": "running"},
        ), patch(
            "backend.services.automation_secret_deletes.pending_count",
            return_value=0,
        ):
            body = client.get("/api/v1/openbao/status", headers=auth_headers).json()
        assert "problem" not in body and "affected" not in body


def test_services_bundle_carries_the_secret_store():
    # pylint: disable=import-outside-toplevel
    from backend.api.proplus_services import build_services

    assert build_services().secret_store is oh
