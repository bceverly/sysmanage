# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""First-boot enrollment snippet endpoints (ROADMAP 28.27): permissions,
single- vs multi-tenant credentials, audit without the secret."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import yaml
from fastapi import HTTPException
from pydantic import ValidationError

from backend.api import first_boot_snippets as api
from backend.security.roles import SecurityRoles

TOKEN = "sme_NewTokenValue0123456789.pq1." + "c" * 64
RECIPES = {"ubuntu": ["apt-get install -y sysmanage-agent"], "macos": ["true"]}


def _user(*roles):
    granted = set(roles)
    return SimpleNamespace(
        id="u-1", userid="admin@example.com", has_role=lambda r: r in granted
    )


ADMIN = _user(SecurityRoles.APPROVE_HOST_REGISTRATION)
TENANT_ADMIN = _user(SecurityRoles.MANAGE_TENANTS)


@pytest.fixture(name="env")
def _env():
    """Patch the collaborators; yield the audit mock."""
    with patch.object(
        api.recipes_mod, "load_recipes", return_value=(RECIPES, "engine", {})
    ), patch.object(
        api, "_default_server_url", return_value="https://sm.example.com"
    ), patch.object(
        api, "_pq_fingerprint", return_value="d" * 64
    ), patch.object(
        api.AuditService, "log"
    ) as audit:
        yield audit


def _mt(enabled):
    return patch.object(api.config, "is_multitenancy_enabled", return_value=enabled)


def _create(body, user=ADMIN, db=None):
    return api.create_first_boot_snippets(
        api.FirstBootSnippetRequest(**body), db=db or MagicMock(), user=user
    )


def _assert_audit_has_no_secret(audit, *secrets):
    assert audit.called
    for call in audit.call_args_list:
        text = repr(call)
        for secret in secrets:
            assert secret not in text


# --- permissions -------------------------------------------------------------


def test_single_tenant_needs_approve_host_registration(env):
    with _mt(False), pytest.raises(HTTPException) as exc:
        _create({}, user=TENANT_ADMIN)
    assert exc.value.status_code == 403
    assert not env.called


def test_multi_tenant_needs_manage_tenants(env):
    with _mt(True), pytest.raises(HTTPException) as exc:
        _create({}, user=ADMIN)
    assert exc.value.status_code == 403


def test_context_permission_and_payload(env):
    with _mt(False):
        with pytest.raises(HTTPException):
            api.first_boot_context(db=MagicMock(), user=_user())
        ctx = api.first_boot_context(db=MagicMock(), user=ADMIN)
    assert ctx.multitenant is False
    assert ctx.can_generate_token is False
    assert ctx.credential == "registration_key"
    assert ctx.server_url == "https://sm.example.com"
    assert ctx.families == ["macos", "ubuntu"]
    with _mt(True):
        ctx = api.first_boot_context(db=MagicMock(), user=TENANT_ADMIN)
    assert ctx.can_generate_token is True and ctx.credential == "enrollment_token"


# --- single-tenant -------------------------------------------------------------


def test_single_tenant_without_credential_waits_for_approval(env):
    with _mt(False):
        resp = _create({})
    assert resp.credential == "none"
    assert resp.requires_approval is True
    assert resp.token is None
    data = yaml.safe_load(resp.cloud_config)
    config = yaml.safe_load(data["write_files"][0]["content"])
    assert config["server"]["url"] == "https://sm.example.com"
    assert config["security"] == {"server_pq_key_sha256": "d" * 64}
    assert "apt-get install -y sysmanage-agent" in resp.shell
    assert resp.recipe_source == "engine"
    details = env.call_args.kwargs["details"]
    assert details["credential"] == "none" and details["token_generated"] is False


def test_single_tenant_refuses_enrollment_token(env):
    with _mt(False), pytest.raises(HTTPException) as exc:
        _create({"enrollment_token": TOKEN})
    assert exc.value.status_code == 400


def test_single_tenant_registration_key(env):
    key = SimpleNamespace(is_usable=lambda: True)
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = key
    with _mt(False):
        resp = _create({"registration_key": "rk_secretkey12345"}, db=db)
    assert resp.credential == "registration_key"
    assert resp.requires_approval is False
    assert 'registration_key: "rk_secretkey12345"' in resp.powershell
    _assert_audit_has_no_secret(env, "rk_secretkey12345")


def test_single_tenant_unusable_registration_key(env):
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None
    with _mt(False), pytest.raises(HTTPException) as exc:
        _create({"registration_key": "rk_secretkey12345"}, db=db)
    assert exc.value.status_code == 400


def test_bad_credential_characters(env):
    with _mt(False), pytest.raises(HTTPException) as exc:
        _create({"registration_key": "rk'; reboot; '"})
    assert exc.value.status_code == 400


def test_bad_server_url(env):
    with _mt(False), pytest.raises(HTTPException) as exc:
        _create({"server_url": "https://sm.example.com/'$(id)"})
    assert exc.value.status_code == 400


def test_server_url_override(env):
    with _mt(False):
        resp = _create({"server_url": "https://agents.example.com:443/"})
    assert resp.server_url == "https://agents.example.com"


# --- multi-tenant ------------------------------------------------------------------


def _registry():
    session = patch("backend.persistence.partitions.partition_session")
    return session


def test_multi_tenant_generates_token_in_request(env):
    captured = {}

    def fake_generate(_session, tenant_id, **kw):
        captured.update(kw, tenant_id=tenant_id)
        return TOKEN, MagicMock()

    with _mt(True), _registry() as psess, patch.object(
        api.enrollment_service, "generate_token", side_effect=fake_generate
    ):
        psess.return_value.__enter__.return_value = MagicMock()
        resp = _create(
            {
                "generate": {
                    "tenant_id": "t-1",
                    "label": "golden image",
                    "expires_in_days": 7,
                    "max_uses": 50,
                }
            },
            user=TENANT_ADMIN,
        )
    assert resp.token == TOKEN and resp.token_generated is True
    assert resp.credential == "enrollment_token"
    assert resp.requires_approval is False
    assert f'enrollment_token: "{TOKEN}"' in resp.cloud_config
    assert captured["tenant_id"] == "t-1" and captured["max_uses"] == 50
    assert captured["label"] == "golden image"
    assert captured["expires_at"] is not None
    details = env.call_args.kwargs["details"]
    assert details["tenant_id"] == "t-1" and details["token_label"] == "golden image"
    _assert_audit_has_no_secret(env, TOKEN, "sme_NewTokenValue")


def test_multi_tenant_generate_defaults_to_active_tenant(env):
    with _mt(True), _registry() as psess, patch.object(
        api, "get_active_tenant", return_value="t-active"
    ), patch.object(
        api.enrollment_service, "generate_token", return_value=(TOKEN, None)
    ) as gen:
        psess.return_value.__enter__.return_value = MagicMock()
        _create({"generate": {"label": "img"}}, user=TENANT_ADMIN)
    assert gen.call_args.args[1] == "t-active"


def test_multi_tenant_generate_without_tenant(env):
    with _mt(True), patch.object(api, "get_active_tenant", return_value=None):
        with pytest.raises(HTTPException) as exc:
            _create({"generate": {"label": "img"}}, user=TENANT_ADMIN)
    assert exc.value.status_code == 400


def test_multi_tenant_generate_failure_is_400(env):
    with _mt(True), _registry() as psess, patch.object(
        api.enrollment_service, "generate_token", side_effect=RuntimeError("fk")
    ):
        psess.return_value.__enter__.return_value = MagicMock()
        with pytest.raises(HTTPException) as exc:
            _create({"generate": {"tenant_id": "x", "label": "i"}}, user=TENANT_ADMIN)
    assert exc.value.status_code == 400


def _engine(resolves):
    engine = SimpleNamespace(resolve_token=lambda *_a: None)
    return patch(
        "backend.multitenancy.seam.engine_module", return_value=engine
    ), patch.object(
        api.enrollment_service,
        "resolve",
        return_value={"tenant_id": "t-9"} if resolves else None,
    )


def test_multi_tenant_pasted_token_checked_not_consumed(env):
    seam_patch, resolve_patch = _engine(True)
    with _mt(True), seam_patch, resolve_patch as resolve, _registry() as psess:
        psess.return_value.__enter__.return_value = MagicMock()
        resp = _create({"enrollment_token": TOKEN}, user=TENANT_ADMIN)
    assert resolve.called
    assert resp.token is None  # the admin already has it
    assert resp.credential == "enrollment_token"
    assert env.call_args.kwargs["details"]["tenant_id"] == "t-9"
    _assert_audit_has_no_secret(env, TOKEN)


def test_multi_tenant_pasted_token_unknown(env):
    seam_patch, resolve_patch = _engine(False)
    with _mt(True), seam_patch, resolve_patch, _registry() as psess:
        psess.return_value.__enter__.return_value = MagicMock()
        with pytest.raises(HTTPException) as exc:
            _create({"enrollment_token": TOKEN}, user=TENANT_ADMIN)
    assert exc.value.status_code == 400


def test_multi_tenant_older_engine_does_not_consume_to_check(env):
    with _mt(True), patch(
        "backend.multitenancy.seam.engine_module", return_value=SimpleNamespace()
    ), patch.object(api.enrollment_service, "resolve") as resolve:
        resp = _create({"enrollment_token": TOKEN}, user=TENANT_ADMIN)
    assert not resolve.called
    assert resp.credential == "enrollment_token"


def test_multi_tenant_refuses_registration_key(env):
    with _mt(True), pytest.raises(HTTPException) as exc:
        _create({"registration_key": "rk_secretkey12345"}, user=TENANT_ADMIN)
    assert exc.value.status_code == 400


def test_multi_tenant_without_credential(env):
    with _mt(True):
        resp = _create({}, user=TENANT_ADMIN)
    assert resp.credential == "none" and resp.requires_approval is True


# --- copy audit ------------------------------------------------------------------


def test_copied_is_audited(env):
    with _mt(False):
        out = api.first_boot_snippet_copied(
            api.SnippetCopied(snippet="powershell"), db=MagicMock(), user=ADMIN
        )
    assert out == {"ok": True}
    assert env.call_args.kwargs["details"] == {"snippet": "powershell"}


def test_copied_permission_and_kind(env):
    with _mt(False), pytest.raises(HTTPException):
        api.first_boot_snippet_copied(
            api.SnippetCopied(snippet="shell"), db=MagicMock(), user=_user()
        )
    with pytest.raises(ValidationError):
        api.SnippetCopied(snippet="secret-dump")


# --- defaults ----------------------------------------------------------------------


def test_default_server_url_production_and_dev():
    with patch.object(
        api.config, "get_config", return_value={"webui": {"public_url": "https://c.x"}}
    ):
        assert api._default_server_url() == "https://c.x"
    with patch.object(
        api.config,
        "get_config",
        return_value={"dev_mode": True, "api": {"port": 8081}},
    ), patch.object(api, "is_dev_mode", return_value=True), patch(
        "backend.api.password_reset.get_dynamic_hostname", return_value="devbox"
    ):
        assert api._default_server_url() == "http://devbox:8081"


def test_pq_fingerprint_tolerates_errors():
    with patch("backend.websocket.pq_link.key_sha256", side_effect=RuntimeError):
        assert api._pq_fingerprint() is None
    with patch("backend.websocket.pq_link.key_sha256", return_value="e" * 64):
        assert api._pq_fingerprint() == "e" * 64


def test_routes_are_registered():
    from backend.main import app  # noqa: PLC0415

    paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/v1/enrollment/first-boot-snippets" in paths
    assert "/api/v1/enrollment/first-boot-snippets/context" in paths
    assert "/api/v1/enrollment/first-boot-snippets/copied" in paths
