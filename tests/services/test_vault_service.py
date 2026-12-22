# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Tests for backend.services.vault_service.

These tests exercise the OpenBAO/Vault HTTP wrapper end-to-end with `requests`
mocked at the session level. The goal is to cover the error branches and the
multiple secret-type code paths that the service supports -- those are the bits
that are easy to regress when the secret taxonomy changes.
"""

from unittest.mock import MagicMock, patch

import pytest
import requests

from backend.services.vault_service import VAULT_DATA_PATH, VaultError, VaultService


@pytest.fixture(autouse=True)
def _isolate_vault_token_file():
    """Keep these tests off the host's real OpenBAO token file.

    ``VaultService.__init__`` resolves its token as ``config token or
    _load_token_file()``, and ``_load_token_file`` reads
    ``/etc/sysmanage/openbao-token`` by default.  On a box that actually runs
    OpenBAO (e.g. a dev / OpenBSD host) that file exists, so ``_make_service``'s
    empty-token path would pick up a live token and the "no token" assertions
    would fail.  Force the file source to empty so each service's token comes
    solely from its (mocked) config.
    """
    with patch(
        "backend.services.vault_service.VaultService._load_token_file",
        return_value="",
    ):
        yield


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _vault_config(enabled=True, token="test-token"):
    return {
        "enabled": enabled,
        "url": "http://vault.example:8200",
        "token": token,
        "mount_path": "secret",
        "timeout": 5,
        "verify_ssl": False,
    }


def _make_service(enabled=True, token="test-token"):
    """Build a VaultService with the global config patched."""
    with patch("backend.services.vault_service.config") as mock_config:
        mock_config.get_vault_config.return_value = _vault_config(
            enabled=enabled, token=token
        )
        svc = VaultService()
    # Each test will replace svc.session with a Mock so we don't hit the network.
    svc.session = MagicMock()
    svc.session.headers = {"X-Vault-Token": token, "Content-Type": "application/json"}
    return svc


def _response(status_code=200, json_body=None, content=b'{"ok": true}'):
    """Shape a fake requests.Response object."""
    resp = MagicMock()
    resp.status_code = status_code
    resp.content = content
    resp.text = content.decode() if isinstance(content, bytes) else str(content)
    if json_body is None:
        json_body = {}
    resp.json.return_value = json_body
    return resp


# ---------------------------------------------------------------------------
# _make_request error branches
# ---------------------------------------------------------------------------


class TestMakeRequestErrorBranches:
    def test_disabled_vault_raises(self):
        svc = _make_service(enabled=False)
        # Re-mock config so the runtime call inside _make_request also sees disabled.
        svc.vault_config = _vault_config(enabled=False)
        with pytest.raises(VaultError, match="not enabled|not_enabled"):
            svc._make_request("GET", "secret/data/foo")

    def test_missing_token_raises(self):
        svc = _make_service(token="")
        svc.vault_config = _vault_config(token="")
        with pytest.raises(VaultError, match="token|no_token"):
            svc._make_request("GET", "secret/data/foo")

    def test_404_returns_empty_dict(self):
        svc = _make_service()
        svc.session.get.return_value = _response(status_code=404, content=b"")
        assert svc._make_request("GET", "secret/data/missing") == {}

    def test_403_raises_permission_denied(self):
        svc = _make_service()
        svc.session.get.return_value = _response(status_code=403, content=b"forbidden")
        with pytest.raises(VaultError, match="permission|denied"):
            svc._make_request("GET", "secret/data/foo")

    def test_500_includes_response_text(self):
        svc = _make_service()
        svc.session.get.return_value = _response(
            status_code=500, content=b"server exploded"
        )
        with pytest.raises(VaultError, match="server exploded|500"):
            svc._make_request("GET", "secret/data/foo")

    def test_unsupported_method_raises(self):
        svc = _make_service()
        with pytest.raises(VaultError, match="method"):
            svc._make_request("PATCH", "secret/data/foo")

    def test_connection_error_wrapped(self):
        svc = _make_service()
        svc.session.get.side_effect = requests.exceptions.ConnectionError("boom")
        with pytest.raises(VaultError, match="connect"):
            svc._make_request("GET", "secret/data/foo")

    def test_timeout_wrapped(self):
        svc = _make_service()
        svc.session.get.side_effect = requests.exceptions.Timeout("slow")
        with pytest.raises(VaultError, match="timed out|timeout"):
            svc._make_request("GET", "secret/data/foo")

    def test_generic_request_exception_wrapped(self):
        svc = _make_service()
        svc.session.get.side_effect = requests.exceptions.RequestException("nope")
        with pytest.raises(VaultError, match="request failed|nope"):
            svc._make_request("GET", "secret/data/foo")

    def test_invalid_json_wrapped(self):
        svc = _make_service()
        bad = _response(status_code=200, content=b"<<not-json>>")
        bad.json.side_effect = ValueError("decode")
        # Replace ValueError with json.JSONDecodeError, which is what the
        # service catches; ValueError is its base class so the wrapper is fine.
        svc.session.get.return_value = bad
        # The service catches json.JSONDecodeError specifically; raise that.
        import json as _json

        bad.json.side_effect = _json.JSONDecodeError("x", "y", 0)
        with pytest.raises(VaultError, match="invalid|response"):
            svc._make_request("GET", "secret/data/foo")

    def test_post_dispatches_to_session_post(self):
        svc = _make_service()
        svc.session.post.return_value = _response(json_body={"data": {"version": 7}})
        out = svc._make_request("POST", "secret/data/foo", {"k": "v"})
        assert out == {"data": {"version": 7}}
        svc.session.post.assert_called_once()

    def test_put_dispatches_to_session_put(self):
        svc = _make_service()
        svc.session.put.return_value = _response(json_body={"ok": 1})
        svc._make_request("PUT", "secret/data/foo", {"k": "v"})
        svc.session.put.assert_called_once()

    def test_delete_dispatches_to_session_delete(self):
        svc = _make_service()
        svc.session.delete.return_value = _response(content=b"")
        out = svc._make_request("DELETE", "secret/delete/foo")
        # 200 + empty content yields {} from the early-return branch.
        assert out == {}


# ---------------------------------------------------------------------------
# store_secret path-shaping logic
# ---------------------------------------------------------------------------


class TestStoreSecretPathShaping:
    """The vault path is derived from secret_type + secret_subtype with several
    fallbacks. Each branch matters because it's how the UI later locates the
    secret -- bad paths mean orphaned data."""

    @pytest.fixture
    def svc(self):
        s = _make_service()
        s.session.put.return_value = _response(json_body={"data": {"version": 1}})
        return s

    def test_ssh_key_with_known_subtype(self, svc):
        out = svc.store_secret("k", "data", "ssh_key", "public")
        assert "/ssh/public/" in out["vault_path"]
        assert out["version"] == 1

    def test_ssh_key_with_unknown_subtype_falls_back_to_private(self, svc):
        out = svc.store_secret("k", "data", "ssh_key", "weird")
        assert "/ssh/private/" in out["vault_path"]

    def test_ssl_certificate_known_subtype(self, svc):
        out = svc.store_secret("k", "d", "ssl_certificate", "intermediate")
        assert "/pki/intermediate/" in out["vault_path"]

    def test_ssl_certificate_unknown_subtype_defaults_to_certificate(self, svc):
        out = svc.store_secret("k", "d", "ssl_certificate", "bogus")
        assert "/pki/certificate/" in out["vault_path"]

    def test_database_credentials_known_subtype(self, svc):
        out = svc.store_secret("k", "d", "database_credentials", "mysql")
        assert "/db/mysql/" in out["vault_path"]

    def test_database_credentials_unknown_defaults_to_postgresql(self, svc):
        out = svc.store_secret("k", "d", "database_credentials", "ibm_db2")
        assert "/db/postgresql/" in out["vault_path"]

    def test_api_keys_lowercase_known_subtype(self, svc):
        out = svc.store_secret("k", "d", "api_keys", "github")
        assert "/api/github/" in out["vault_path"]

    def test_api_keys_lowercase_unknown_defaults_to_github(self, svc):
        out = svc.store_secret("k", "d", "api_keys", "made_up")
        assert "/api/github/" in out["vault_path"]

    def test_api_key_titlecase_known_subtype(self, svc):
        out = svc.store_secret("k", "d", "API Key", "grafana")
        assert "/api/grafana/" in out["vault_path"]

    def test_api_key_titlecase_unknown_defaults_to_default(self, svc):
        out = svc.store_secret("k", "d", "API Key", "made_up")
        assert "/api/default/" in out["vault_path"]

    def test_unknown_type_falls_through_to_subtype_or_default(self, svc):
        out_with = svc.store_secret("k", "d", "weirdtype", "specific")
        assert "/weirdtype/specific/" in out_with["vault_path"]
        out_without = svc.store_secret("k", "d", "weirdtype", None)
        assert "/weirdtype/default/" in out_without["vault_path"]

    def test_store_secret_propagates_vault_error(self):
        svc = _make_service()
        svc.session.put.return_value = _response(status_code=500, content=b"vault down")
        with pytest.raises(VaultError):
            svc.store_secret("k", "d", "ssh_key", "public")

    def test_store_secret_wraps_unexpected_exception(self):
        svc = _make_service()
        svc.session.put.side_effect = RuntimeError("explode")
        with pytest.raises(VaultError, match="store secret|explode"):
            svc.store_secret("k", "d", "ssh_key", "public")

    def test_store_secret_returns_none_version_when_missing(self):
        svc = _make_service()
        # Vault sometimes returns no "data" -- service should not blow up.
        svc.session.put.return_value = _response(json_body={})
        out = svc.store_secret("k", "d", "ssh_key", "public")
        assert out["version"] is None
        assert out["vault_path"].startswith("secret/data/secrets/ssh/")
        # A per-row reference, never the server's own token (ROADMAP 28.5)
        assert out["vault_token"] != svc.token
        assert out["vault_token"].startswith("ref-")


# ---------------------------------------------------------------------------
# retrieve_secret
# ---------------------------------------------------------------------------


class TestRetrieveSecret:
    def test_returns_inner_data(self):
        svc = _make_service()
        svc.session.get.return_value = _response(
            json_body={"data": {"data": {"content": "hunter2"}}}
        )
        assert svc.retrieve_secret("secret/data/foo") == {"content": "hunter2"}

    def test_missing_outer_data_raises(self):
        svc = _make_service()
        # 404 path returns {} which then lacks "data" key.
        svc.session.get.return_value = _response(status_code=404, content=b"")
        with pytest.raises(VaultError, match="not found|not_found"):
            svc.retrieve_secret("secret/data/foo")

    def test_empty_inner_data_raises(self):
        svc = _make_service()
        svc.session.get.return_value = _response(json_body={"data": {"data": {}}})
        with pytest.raises(VaultError, match="invalid|format"):
            svc.retrieve_secret("secret/data/foo")

    def test_a_stored_token_is_never_used(self):
        """A row's stored value is a reference; an old row's copy of a former
        server token must not be sent (ROADMAP 28.5)."""
        svc = _make_service(token="default-tok")
        seen = []

        def _get(*_a, **_k):
            seen.append(svc.session.headers["X-Vault-Token"])
            return _response(json_body={"data": {"data": {"x": 1}}})

        svc.session.get.side_effect = _get
        svc.retrieve_secret("secret/data/foo", vault_token="old-root-tok")
        assert seen == ["default-tok"]
        assert svc.session.headers["X-Vault-Token"] == "default-tok"

    def test_unexpected_exception_wrapped(self):
        svc = _make_service()
        svc.session.get.side_effect = RuntimeError("unexpected")
        with pytest.raises(VaultError, match="retrieve|unexpected"):
            svc.retrieve_secret("secret/data/foo")


# ---------------------------------------------------------------------------
# delete_secret -- the multi-step KV v2 destroy dance
# ---------------------------------------------------------------------------


class TestDeleteSecret:
    def _wire_get_for_version(self, svc, version=3):
        svc.session.get.return_value = _response(
            json_body={"data": {"metadata": {"version": version}}}
        )

    def test_happy_path_is_one_metadata_delete(self):
        """One DELETE on <mount>/metadata/<path> removes every version: it is
        what the least-privilege app policy grants (no delete/ or destroy/)."""
        svc = _make_service()
        self._wire_get_for_version(svc, version=4)
        svc.session.delete.return_value = _response(content=b"")

        path = f"secret{VAULT_DATA_PATH}secrets/ssh/private/abc"
        assert svc.delete_secret(path) is True

        svc.session.delete.assert_called_once()
        assert "/metadata/secrets/ssh/private/abc" in svc.session.delete.call_args[0][0]
        svc.session.put.assert_not_called()

    def test_permission_denied_on_delete_and_destroy_is_not_needed(self):
        """The 2026-12-22 lab failure: the app token may not use delete/ or
        destroy/.  Those routes are never tried when metadata delete works."""
        svc = _make_service()
        self._wire_get_for_version(svc)

        def _delete(url, **_kw):
            if "/metadata/" in url:
                return _response(content=b"")
            return _response(status_code=403, content=b"permission denied")

        svc.session.delete.side_effect = _delete
        svc.session.put.return_value = _response(status_code=403, content=b"denied")
        assert svc.delete_secret("secret/data/secrets/automation/server/x") is True
        svc.session.put.assert_not_called()

    def test_secret_already_gone_returns_true(self):
        """If the GET for version returns an empty body, the secret was already
        deleted -- service should treat that as success."""
        svc = _make_service()
        svc.session.get.return_value = _response(
            status_code=404, content=b""
        )  # _make_request returns {}
        assert svc.delete_secret("secret/data/secrets/ssh/private/x") is True
        # Nothing is deleted or destroyed.
        svc.session.delete.assert_not_called()
        svc.session.put.assert_not_called()

    def test_metadata_failure_falls_back_to_destroy_of_version(self):
        svc = _make_service()
        self._wire_get_for_version(svc, version=4)
        # metadata delete refused, soft delete fine, destroy fine
        svc.session.delete.side_effect = [
            _response(status_code=403, content=b"denied"),
            _response(content=b""),
        ]
        svc.session.put.return_value = _response(content=b"")
        assert svc.delete_secret("secret/data/secrets/ssh/private/x") is True
        assert svc.session.delete.call_count == 2
        _args, destroy_kwargs = svc.session.put.call_args
        assert destroy_kwargs["json"] == {"versions": [4]}

    def test_version_lookup_failure_falls_back_to_v1(self):
        svc = _make_service()
        # Make the GET raise an unexpected error mid-call. The service treats
        # any exception during version detection as "fall back to v1".
        svc.session.get.side_effect = RuntimeError("flaky")
        svc.session.delete.side_effect = [
            requests.exceptions.RequestException("metadata fail"),
            _response(content=b""),
        ]
        svc.session.put.return_value = _response(content=b"")
        assert svc.delete_secret("secret/data/secrets/ssh/private/x") is True
        _args, destroy_kwargs = svc.session.put.call_args
        assert destroy_kwargs["json"] == {"versions": [1]}

    def test_soft_delete_failure_does_not_abort_the_fallback(self):
        svc = _make_service()
        self._wire_get_for_version(svc)
        # metadata delete and soft delete both fail; destroy works.
        svc.session.delete.side_effect = [
            requests.exceptions.RequestException("metadata fail"),
            requests.exceptions.RequestException("soft fail"),
        ]
        svc.session.put.return_value = _response(content=b"")
        assert svc.delete_secret("secret/data/secrets/ssh/private/x") is True

    def test_destroy_failure_with_not_found_returns_true(self):
        svc = _make_service()
        self._wire_get_for_version(svc)
        svc.session.delete.side_effect = [
            requests.exceptions.RequestException("metadata fail"),
            _response(content=b""),
        ]
        # Destroy says the version is gone -- already deleted.
        svc.session.put.return_value = _response(
            status_code=400, content=b"version not found"
        )
        assert svc.delete_secret("secret/data/secrets/ssh/private/x") is True

    def test_everything_failing_raises(self):
        """OpenBAO refusing (or down) is an error, so the caller keeps the
        path to retry (automation_secret_deletes)."""
        svc = _make_service()
        self._wire_get_for_version(svc)
        svc.session.delete.return_value = _response(
            status_code=500, content=b"vault on fire"
        )
        svc.session.put.return_value = _response(
            status_code=500, content=b"vault on fire"
        )
        with pytest.raises(VaultError):
            svc.delete_secret("secret/data/secrets/ssh/private/x")

    def test_token_swap_is_restored_on_exception(self):
        svc = _make_service(token="primary")
        svc.session.get.side_effect = RuntimeError("blow up")
        svc.session.delete.return_value = _response(content=b"")
        svc.session.put.return_value = _response(content=b"")
        svc.delete_secret("secret/data/secrets/ssh/private/x", vault_token="other")
        # Even though we threw mid-call, the original token must be restored.
        assert svc.session.headers["X-Vault-Token"] == "primary"


# ---------------------------------------------------------------------------
# test_connection
# ---------------------------------------------------------------------------


class TestConnection:
    def test_connection_ok_returns_connected(self):
        svc = _make_service()
        svc.session.get.return_value = _response(
            json_body={"version": "1.15.0", "initialized": True}
        )
        out = svc.test_connection()
        assert out["status"] == "connected"
        assert out["vault_info"]["version"] == "1.15.0"

    def test_connection_vault_error_returns_error_status(self):
        svc = _make_service(enabled=False)
        svc.vault_config = _vault_config(enabled=False)
        out = svc.test_connection()
        assert out["status"] == "error"
        # The reason goes to the log; the caller gets a fixed message.
        assert "enabled" not in out["error"].lower()
        assert "secrets store" in out["error"]

    def test_connection_unexpected_exception_returns_error_status(self):
        svc = _make_service()
        # Force the session itself to raise something not derived from
        # RequestException so we exercise the bare ``except Exception`` arm.
        svc.session.get.side_effect = RuntimeError("oops")
        out = svc.test_connection()
        assert out["status"] == "error"
        # The exception text must not leak to the caller.
        assert "oops" not in out["error"]
        assert "secrets store" in out["error"]
