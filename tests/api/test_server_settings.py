# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Tests for the server-scoped configuration settings API (Phase 13.1.H).

Exercises GET (effective values) and PUT (persist to the DB, read back),
using a real signed token so JWTBearer + get_current_user both pass.
"""

import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api import server_settings
from backend.auth.auth_bearer import require_authenticated_user
from backend.auth.auth_handler import sign_jwt


def _client():
    app = FastAPI()
    # Phase 13.2.1: the router carries relative paths now (/settings); the /api/v1
    # prefix is added at registration.  Mount under /api/v1 here to exercise the
    # canonical versioned surface (the deprecated /api alias was retired with the
    # API-version bridge).
    app.include_router(server_settings.router, prefix="/api/v1")
    # PUT /settings needs Manage Server Settings (28.5); this user has it.
    app.dependency_overrides[require_authenticated_user] = lambda: SimpleNamespace(
        has_role=lambda _role: True
    )
    return TestClient(app)


def _auth():
    return {"Authorization": f"Bearer {sign_jwt('admin@sysmanage.org')}"}


def test_get_returns_known_settings(engine):
    resp = _client().get("/api/v1/settings", headers=_auth())
    assert resp.status_code == 200
    keys = {s["key"] for s in resp.json()["settings"]}
    assert {"heartbeat_timeout", "jwt_auth_timeout", "email_enabled"} <= keys


def test_requires_auth(engine):
    resp = _client().get("/api/v1/settings")
    assert resp.status_code in (401, 403)


def test_put_persists_and_reads_back(engine):
    client = _client()
    put = client.put(
        "/api/v1/settings",
        json={"settings": {"heartbeat_timeout": 11, "email_enabled": True}},
        headers=_auth(),
    )
    assert put.status_code == 200
    by_key = {s["key"]: s["value"] for s in put.json()["settings"]}
    assert by_key["heartbeat_timeout"] == 11
    assert by_key["email_enabled"] is True

    # A fresh GET reflects the persisted DB values.
    got = {
        s["key"]: s["value"]
        for s in client.get("/api/v1/settings", headers=_auth()).json()["settings"]
    }
    assert got["heartbeat_timeout"] == 11
    assert got["email_enabled"] is True


def test_unknown_keys_ignored(engine):
    resp = _client().put(
        "/api/v1/settings",
        json={"settings": {"not_a_real_setting": 999}},
        headers=_auth(),
    )
    assert resp.status_code == 200
    keys = {s["key"] for s in resp.json()["settings"]}
    assert "not_a_real_setting" not in keys


def test_int_coercion(engine):
    client = _client()
    client.put(
        "/api/v1/settings",
        json={"settings": {"jwt_auth_timeout": "7200"}},  # string -> int
        headers=_auth(),
    )
    got = {
        s["key"]: s["value"]
        for s in client.get("/api/v1/settings", headers=_auth()).json()["settings"]
    }
    assert got["jwt_auth_timeout"] == 7200


def test_email_password_is_write_only_and_goes_to_openbao(engine):
    """The SMTP password is stored in OpenBAO (not the settings DB) and never
    returned to the client."""
    from unittest.mock import patch

    client = _client()
    with patch(
        "backend.config.secrets_service.store_config_secrets", return_value=True
    ) as store:
        put = client.put(
            "/api/v1/settings",
            json={"settings": {"email_password": "hunter2"}},
            headers=_auth(),
        )
    assert put.status_code == 200
    # Routed to OpenBAO under the smtp_password key, not set_setting.
    store.assert_called_once()
    assert store.call_args[0][0] == {"smtp_password": "hunter2"}
    # The value is never echoed back.
    pw = next(s for s in put.json()["settings"] if s["key"] == "email_password")
    assert pw["value"] == ""
    assert pw["type"] == "secret"


def test_blank_email_password_does_not_overwrite(engine):
    from unittest.mock import patch

    client = _client()
    with patch(
        "backend.config.secrets_service.store_config_secrets", return_value=True
    ) as store:
        client.put(
            "/api/v1/settings",
            json={"settings": {"email_password": ""}},
            headers=_auth(),
        )
    store.assert_not_called()  # blank = keep current


# --- Per-tenant email scoping (Phase 13.1) ---------------------------------


def test_email_setting_routes_to_tenant_scope_when_mt_enabled(engine):
    from unittest.mock import patch

    client = _client()
    with patch.object(
        server_settings.config, "is_multitenancy_enabled", return_value=True
    ), patch.object(server_settings, "get_active_tenant", return_value="t-9"), patch(
        "backend.config.settings_service.set_tenant_setting", return_value=True
    ) as set_tenant, patch(
        "backend.config.settings_service.set_setting", return_value=True
    ) as set_server:
        put = client.put(
            "/api/v1/settings",
            json={"settings": {"email_host": "mx.tenant"}},
            headers=_auth(),
        )
    assert put.status_code == 200
    set_tenant.assert_called_once_with("t-9", "email_host", "mx.tenant")
    # email did NOT go to the server scope
    assert all(c.args[0] != "email_host" for c in set_server.call_args_list)


def test_non_email_setting_stays_server_scoped_under_mt(engine):
    from unittest.mock import patch

    client = _client()
    with patch.object(
        server_settings.config, "is_multitenancy_enabled", return_value=True
    ), patch.object(server_settings, "get_active_tenant", return_value="t-9"), patch(
        "backend.config.settings_service.set_tenant_setting", return_value=True
    ) as set_tenant, patch(
        "backend.config.settings_service.set_setting", return_value=True
    ) as set_server:
        client.put(
            "/api/v1/settings",
            json={"settings": {"heartbeat_timeout": 7}},
            headers=_auth(),
        )
    set_server.assert_any_call("heartbeat_timeout", 7)
    set_tenant.assert_not_called()


def test_email_password_routes_to_tenant_openbao_when_mt_enabled(engine):
    from unittest.mock import patch

    client = _client()
    with patch.object(
        server_settings.config, "is_multitenancy_enabled", return_value=True
    ), patch.object(server_settings, "get_active_tenant", return_value="t-9"), patch(
        "backend.config.secrets_service.store_tenant_secrets", return_value=True
    ) as store_tenant, patch(
        "backend.config.secrets_service.store_config_secrets", return_value=True
    ) as store_server:
        client.put(
            "/api/v1/settings",
            json={"settings": {"email_password": "hunter2"}},
            headers=_auth(),
        )
    store_tenant.assert_called_once_with("t-9", {"smtp_password": "hunter2"})
    store_server.assert_not_called()


def test_email_uses_server_scope_when_mt_disabled(engine):
    from unittest.mock import patch

    client = _client()
    # Even if a tenant id is somehow present, MT-disabled forces server scope.
    with patch.object(
        server_settings.config, "is_multitenancy_enabled", return_value=False
    ), patch.object(server_settings, "get_active_tenant", return_value="t-9"), patch(
        "backend.config.settings_service.set_tenant_setting", return_value=True
    ) as set_tenant, patch(
        "backend.config.settings_service.set_setting", return_value=True
    ) as set_server:
        client.put(
            "/api/v1/settings",
            json={"settings": {"email_host": "mx.server"}},
            headers=_auth(),
        )
    set_server.assert_any_call("email_host", "mx.server")
    set_tenant.assert_not_called()


def test_ipapi_fallback_is_off_by_default_and_editable(engine):
    """2026-12-14: no host address leaves the server unless an admin turns
    the ipapi.co fallback on; the local GeoLite2 lookup stays on."""
    client = _client()
    got = {
        s["key"]: s
        for s in client.get("/api/v1/settings", headers=_auth()).json()["settings"]
    }
    assert got["geo_lookup_ipapi_fallback_enabled"]["value"] is False
    assert got["geo_lookup_ipapi_fallback_enabled"]["group"] == "geolocation"
    assert got["geo_lookup_enabled"]["value"] is True

    put = client.put(
        "/api/v1/settings",
        json={"settings": {"geo_lookup_ipapi_fallback_enabled": True}},
        headers=_auth(),
    )
    by_key = {s["key"]: s["value"] for s in put.json()["settings"]}
    assert by_key["geo_lookup_ipapi_fallback_enabled"] is True


# -- Pro+ live engine update settings (2026-12-26: out of sysmanage.yaml) ---------

ENGINE_KEYS = {
    "engine_swap_check_minutes": 3,
    "engine_swap_drain_seconds": 600,
    "engine_recycle_mb": 64,
    "engine_recycle_hours": 24,
    "engine_recycle_quiet_minutes": 30,
    "engine_recycle": True,
}


def _values(resp):
    return {s["key"]: s["value"] for s in resp.json()["settings"]}


def test_engine_update_settings_are_listed_with_their_defaults(engine):
    resp = _client().get("/api/v1/settings", headers=_auth())
    groups = {s["key"]: s["group"] for s in resp.json()["settings"]}
    values = _values(resp)
    for key, default in ENGINE_KEYS.items():
        assert groups[key] == "engine_updates"
        assert values[key] == default


def test_engine_update_settings_fall_back_to_the_yaml(engine):
    from unittest.mock import patch  # pylint: disable=import-outside-toplevel

    yaml = {"engine_recycle_mb": 128, "engine_recycle": False}

    def from_yaml(path):
        return yaml.get(path[1]) if path[0] == "license" else None

    with patch.object(server_settings, "_yaml_value", from_yaml):
        values = _values(_client().get("/api/v1/settings", headers=_auth()))
    assert values["engine_recycle_mb"] == 128
    assert values["engine_recycle"] is False


def test_engine_update_settings_save_and_win_over_the_yaml(engine):
    from unittest.mock import patch  # pylint: disable=import-outside-toplevel

    from backend.licensing import (  # pylint: disable=import-outside-toplevel
        engine_settings,
    )

    client = _client()
    put = client.put(
        "/api/v1/settings",
        json={"settings": {"engine_recycle_hours": 6, "engine_recycle": False}},
        headers=_auth(),
    )
    assert put.status_code == 200
    yaml = {"license": {"engine_recycle_hours": 48, "engine_recycle": True}}
    with patch.object(engine_settings, "get_config", return_value=yaml):
        assert engine_settings.number("engine_recycle_hours") == 6
        assert engine_settings.recycle_enabled() is False


def test_a_value_below_the_minimum_is_refused_and_nothing_is_saved(engine):
    client = _client()
    resp = client.put(
        "/api/v1/settings",
        json={"settings": {"heartbeat_timeout": 9, "engine_recycle_mb": 0}},
        headers=_auth(),
    )
    assert resp.status_code == 422
    assert "engine_recycle_mb" in resp.json()["detail"]
    values = _values(client.get("/api/v1/settings", headers=_auth()))
    assert values["engine_recycle_mb"] == 64
    assert values["heartbeat_timeout"] != 9


def test_a_change_is_audited(engine):
    from sqlalchemy.orm import (  # pylint: disable=import-outside-toplevel
        sessionmaker,
    )

    from backend.persistence.models import (  # pylint: disable=import-outside-toplevel
        AuditLog,
    )

    client = _client()
    assert (
        client.put(
            "/api/v1/settings",
            json={"settings": {"engine_swap_check_minutes": 7}},
            headers=_auth(),
        ).status_code
        == 200
    )
    with sessionmaker(bind=engine)() as session:
        rows = (
            session.query(AuditLog)
            .filter(AuditLog.entity_name == "Configuration")
            .all()
        )
    assert rows, "no audit entry for the settings change"
    assert "engine_swap_check_minutes" in rows[-1].description
    details = rows[-1].details
    if isinstance(details, str):
        details = json.loads(details)
    assert details["changed"]["engine_swap_check_minutes"]["to"] == 7
