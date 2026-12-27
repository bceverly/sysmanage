# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The real app is wired to show an OpenBAO outage (ROADMAP 28.5): the
secret store readiness probe is public and up/down only, and an uncaught
OpenBAO error is answered by its own handler, not the bare 500.  Behavior
in detail: tests/test_openbao_outage_everywhere.py."""

from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.main import app
from backend.services import openbao_health
from backend.services.vault_service import VaultError


def test_vault_error_has_its_own_handler():
    assert VaultError in app.exception_handlers


def test_readiness_probe_needs_no_login_and_says_up_or_down():
    client = TestClient(app)
    with patch.object(
        openbao_health,
        "status",
        return_value={"configured": True, "reachable": True, "sealed": True},
    ):
        response = client.get("/api/health/secrets")
    assert response.status_code == 503
    assert response.json() == {"status": "unhealthy", "secret_store": "down"}
    with patch.object(
        openbao_health,
        "status",
        return_value={"configured": False, "reachable": None, "sealed": None},
    ):
        response = client.get("/api/health/secrets")
    assert response.status_code == 200
