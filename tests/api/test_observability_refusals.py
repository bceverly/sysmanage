# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Graylog / OpenTelemetry endpoints answer a platform refusal with a
reason-coded 409, not the false "engine not loaded" 503 -- ROADMAP 28.16 G8."""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from backend.persistence import models


def _host(session, platform, release=None, fqdn="h.example"):
    host = models.Host(
        active=True,
        fqdn=fqdn,
        platform=platform,
        platform_release=release,
        approval_status="approved",
        last_access=datetime.now(timezone.utc),
    )
    session.add(host)
    session.commit()
    session.refresh(host)
    return host


def _engine(loaded):
    return patch("backend.api.host_graylog.engine_loaded", return_value=loaded)


class TestGraylogEligibility:
    def test_requires_auth(self, client):
        resp = client.get(
            "/api/v1/host/00000000-0000-0000-0000-000000000001/graylog_eligibility"
        )
        assert resp.status_code in (401, 403)

    def test_macos_is_not_eligible_with_its_reason(self, client, auth_headers, session):
        host = _host(session, "macOS", "Sequoia 15.6")
        with _engine(True):
            resp = client.get(
                f"/api/v1/host/{host.id}/graylog_eligibility", headers=auth_headers
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["eligible"] is False
        assert body["reason"] == "unsupported_platform"
        assert body["detail"]

    def test_bsd_is_eligible_for_syslog_only(self, client, auth_headers, session):
        host = _host(session, "OpenBSD", "7.6")
        with _engine(True):
            body = client.get(
                f"/api/v1/host/{host.id}/graylog_eligibility", headers=auth_headers
            ).json()
        assert body["eligible"] is True
        assert body["mechanisms"] == ["syslog_tcp", "syslog_udp"]

    def test_no_engine_is_its_own_reason(self, client, auth_headers, session):
        host = _host(session, "Linux", "Ubuntu 24.04")
        with _engine(False):
            body = client.get(
                f"/api/v1/host/{host.id}/graylog_eligibility", headers=auth_headers
            ).json()
        assert body["eligible"] is False
        assert body["reason"] == "engine_not_loaded"
        assert body["mechanisms"] is None

    def test_unknown_host_is_404(self, client, auth_headers):
        resp = client.get(
            "/api/v1/host/00000000-0000-0000-0000-000000000009/graylog_eligibility",
            headers=auth_headers,
        )
        assert resp.status_code == 404


class TestGraylogAttachRefusal:
    def _attach(self, client, auth_headers, host, mechanism):
        return client.post(
            f"/api/v1/host/{host.id}/attach_to_graylog",
            json={"mechanism": mechanism, "graylog_server": "gl", "port": 514},
            headers=auth_headers,
        )

    def test_macos_attach_is_409_not_503(self, client, auth_headers, session):
        host = _host(session, "macOS", "Sequoia 15.6")
        resp = self._attach(client, auth_headers, host, "syslog_tcp")
        assert resp.status_code == 409
        assert resp.json()["reason"] == "unsupported_platform"

    def test_gelf_on_netbsd_is_refused(self, client, auth_headers, session):
        host = _host(session, "NetBSD", "10.1")
        resp = self._attach(client, auth_headers, host, "gelf_tcp")
        assert resp.status_code == 409
        assert resp.json()["reason"] == "mechanism_unsupported"

    def test_supported_platform_without_engine_is_still_503(
        self, client, auth_headers, session
    ):
        host = _host(session, "Linux", "Ubuntu 24.04")
        with patch(
            "backend.api.host_graylog.try_engine_graylog_attach", return_value=None
        ):
            resp = self._attach(client, auth_headers, host, "syslog_tcp")
        assert resp.status_code == 503


class TestOpenTelemetryRefusal:
    @pytest.fixture(autouse=True)
    def _otel_role(self):
        # The test admin's role cache lacks DEPLOY_OPENTELEMETRY; the
        # permission gate is not what these tests are about.
        with patch.object(models.User, "has_role", return_value=True):
            yield

    def _url(self, host, action):
        return f"/api/v1/opentelemetry/hosts/{host.id}/{action}"

    def test_suse_deploy_is_409_with_reason(self, client, auth_headers, session):
        host = _host(session, "Linux", "SLES 15.6")
        resp = client.post(
            self._url(host, "deploy-opentelemetry"), headers=auth_headers
        )
        assert resp.status_code == 409, resp.text
        assert resp.json()["reason"] == "unsupported_platform"

    def test_supported_host_without_engine_is_503(self, client, auth_headers, session):
        # FreeBSD: the plan token needs no package inventory (the test ORM
        # mirror has no software_package table).
        host = _host(session, "FreeBSD", "14.2-RELEASE")
        with patch(
            "backend.api.opentelemetry.deployment.engine_loaded", return_value=False
        ):
            resp = client.post(
                self._url(host, "deploy-opentelemetry"), headers=auth_headers
            )
        assert resp.status_code == 503
