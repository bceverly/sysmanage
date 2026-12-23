# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""nginx's proxy secret through a real FastAPI app (2026-12-22).

A local process that talks to the backend's loopback port and sends a
host's certificate in X-SSL-Client-Cert, without nginx's secret, must look
exactly like a connection that presented no certificate -- to a route that
reads the header as a FastAPI ``Header`` (host registration), one that reads
``request.headers`` (the sealed poll) and a WebSocket (the agent connection).
And the server app itself must run the check before anything else.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

from types import SimpleNamespace
from typing import Optional

import pytest
from fastapi import FastAPI, Header, Request, WebSocket
from fastapi.testclient import TestClient

from backend.api import agent_mtls_settings
from backend.security import proxy_auth
from backend.startup.proxy_auth_middleware import SCOPE_KEY, ProxyAuthMiddleware

SECRET = "0123456789abcdef" * 4
CERT = "-----BEGIN%20CERTIFICATE-----%0Ahost%0A-----END%20CERTIFICATE-----%0A"


@pytest.fixture
def secret(tmp_path, monkeypatch):
    path = tmp_path / proxy_auth.SNIPPET_NAME
    path.write_text(f'set $sysmanage_proxy_auth "{SECRET}";\n', encoding="ascii")
    monkeypatch.setenv(proxy_auth.ENV_VAR, str(path))
    proxy_auth.reset_for_tests()
    yield
    proxy_auth.reset_for_tests()


@pytest.fixture
def client(secret):
    app = FastAPI()

    @app.get("/header")
    def by_header(
        client_cert: Optional[str] = Header(default=None, alias="X-SSL-Client-Cert"),
    ):
        return {"cert": client_cert}

    @app.get("/request")
    def by_request(request: Request):
        return {
            "cert": request.headers.get("x-ssl-client-cert"),
            "client": request.client.host,
            "secret_seen": request.headers.get(proxy_auth.HEADER),
        }

    @app.websocket("/ws")
    async def socket(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_json(
            {
                "cert": websocket.headers.get("x-ssl-client-cert"),
                "client": websocket.client.host,
            }
        )
        await websocket.close()

    app.add_middleware(ProxyAuthMiddleware)
    # A local process: the same loopback peer nginx uses.
    with TestClient(app, client=("127.0.0.1", 51000)) as test_client:
        yield test_client


def test_forged_header_is_no_certificate_for_every_reader(client):
    forged = {"X-SSL-Client-Cert": CERT}
    assert client.get("/header", headers=forged).json() == {"cert": None}
    assert client.get("/request", headers=forged).json()["cert"] is None
    with client.websocket_connect("/ws", headers=forged) as ws:
        assert ws.receive_json()["cert"] is None


def test_forged_header_with_a_guessed_secret_is_refused(client):
    headers = {
        "X-SSL-Client-Cert": CERT,
        "X-SysManage-Proxy-Auth": "f" * 64,
        "X-Forwarded-For": "203.0.113.7",
    }
    body = client.get("/request", headers=headers).json()
    assert body == {"cert": None, "client": "127.0.0.1", "secret_seen": None}


def test_nginx_with_the_secret_is_believed(client):
    headers = {
        "X-SSL-Client-Cert": CERT,
        "X-SysManage-Proxy-Auth": SECRET,
        "X-Forwarded-For": "203.0.113.7",
    }
    assert client.get("/header", headers=headers).json() == {"cert": CERT}
    body = client.get("/request", headers=headers).json()
    assert body == {"cert": CERT, "client": "203.0.113.7", "secret_seen": None}
    with client.websocket_connect("/ws", headers=headers) as ws:
        assert ws.receive_json() == {"cert": CERT, "client": "203.0.113.7"}
    # nginx has been seen: a local process's address header is not believed.
    local = client.get("/request", headers={"X-Forwarded-For": "203.0.113.7"}).json()
    assert local["client"] == "127.0.0.1"


def test_server_app_checks_the_secret_first():
    """Outermost user middleware, and uvicorn's own proxy headers off."""
    from backend import main  # pylint: disable=import-outside-toplevel

    assert main.app.user_middleware[0].cls is ProxyAuthMiddleware
    with open(main.__file__, encoding="utf-8") as handle:
        source = handle.read()
    assert '"proxy_headers": False' in source


def test_settings_card_reports_the_request_verdict(monkeypatch):
    monkeypatch.setattr(agent_mtls_settings, "dev_mode_enabled", lambda: False)

    def request(verdict):
        return SimpleNamespace(scope={SCOPE_KEY: verdict} if verdict else {})

    status = agent_mtls_settings._nginx_proxy_status  # pylint: disable=protected-access
    assert status(request(proxy_auth.VERIFIED)) == "ok"
    assert status(request(proxy_auth.MISSING)) == "not_sent"
    assert status(request(proxy_auth.NO_SECRET)) == "not_configured"
    assert status(request(None)) is None
    assert status(None) is None
    monkeypatch.setattr(agent_mtls_settings, "dev_mode_enabled", lambda: True)
    assert status(request(proxy_auth.MISSING)) is None
