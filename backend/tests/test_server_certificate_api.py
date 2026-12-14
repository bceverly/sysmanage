# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server certificate on the post-quantum status API (28.29)."""

import pytest
from fastapi import HTTPException

from backend.api import post_quantum_settings as api
from backend.services import post_quantum, server_certificate

CERT = {
    "report": {"leaf": {"issuer": "CN=R11,O=Let's Encrypt"}, "strength": "classical"},
    "issuer_vendor": None,
    "vendors": [],
    "available": [],
    "agents": {"can": 1, "cannot": 0, "unknown": 0, "blocking": []},
    "kind": None,
    "banner": True,
    "vendors_reviewed": "2026-12-14",
}


def _summary():
    return {
        "required": False,
        "hosts": {"post_quantum": 1, "classical": 0, "unknown": 0, "not_ready": []},
        "left_out": [],
        "server_certificate": CERT,
    }


def test_the_status_carries_the_server_certificate(monkeypatch):
    monkeypatch.setattr(api, "_admin", lambda _user: False)
    monkeypatch.setattr(post_quantum, "summary", _summary)
    status = api.get_post_quantum(user="viewer@example.test")
    assert status.server_certificate == CERT
    assert status.model_dump()["server_certificate"]["vendors_reviewed"] == "2026-12-14"


def test_an_administrator_can_check_again(monkeypatch):
    calls = []
    monkeypatch.setattr(api, "_admin", lambda _user: True)
    monkeypatch.setattr(post_quantum, "summary", _summary)
    monkeypatch.setattr(server_certificate, "refresh", lambda: calls.append(1))
    status = api.refresh_server_certificate(user="admin@example.test")
    assert calls == [1]
    assert status.can_change is True


def test_only_an_administrator_can_check_again(monkeypatch):
    monkeypatch.setattr(api, "_admin", lambda _user: False)
    monkeypatch.setattr(server_certificate, "refresh", pytest.fail)
    with pytest.raises(HTTPException) as caught:
        api.refresh_server_certificate(user="viewer@example.test")
    assert caught.value.status_code == 403
    assert caught.value.detail["code"] == "admin_required"


def test_the_route_is_registered_beside_the_post_quantum_routes():
    paths = {route.path for route in api.router.routes}
    assert "/security/server-certificate/refresh" in paths
    assert "/security/post-quantum" in paths


def test_a_broken_certificate_view_never_breaks_the_status(monkeypatch):
    def boom(_agents):
        raise RuntimeError("bad vendor file")

    monkeypatch.setattr(server_certificate, "view", boom)
    # pylint: disable-next=protected-access
    assert post_quantum._server_certificate({}) is None
