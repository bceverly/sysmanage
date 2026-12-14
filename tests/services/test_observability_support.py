# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Which hosts can take OpenTelemetry and Graylog -- ROADMAP 28.16 G8."""

# pylint: disable=protected-access

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from backend.api.opentelemetry.eligibility import _ineligible_reasons
from backend.services import observability_support as support


def _host(platform, release=None, details=None):
    return SimpleNamespace(
        id="00000000-0000-0000-0000-000000000001",
        fqdn="h.example",
        platform=platform,
        platform_release=release,
        os_details=details,
    )


def _db(*managers):
    db = MagicMock()
    rows = [(m,) for m in managers]
    db.query.return_value.filter.return_value.distinct.return_value.limit.return_value.all.return_value = (
        rows
    )
    return db


@pytest.mark.parametrize(
    "host",
    [
        _host("OpenBSD", "7.6"),
        _host("NetBSD", "10.1"),
        _host("FreeBSD", "14.2-RELEASE"),
        _host("macOS", "Sequoia 15.6"),
        _host("Windows", "11"),
        _host("Linux", "Ubuntu 24.04"),
        _host("Linux", "Rocky 9.5"),
    ],
)
def test_otel_is_supported_where_the_engine_builds_a_plan(host):
    # OpenBSD and NetBSD were excluded by name in eligibility although the
    # engine builds plans for both; macOS got a false "engine missing".
    with patch.object(support, "_engine", return_value=None):
        assert support.otel_refusal(host, _db()) is None


@pytest.mark.parametrize(
    "release", ["openSUSE Leap 15.6", "SLES 15.6", "Alpine 3.21.0"]
)
def test_otel_refused_with_a_reason_where_there_is_no_plan(release):
    with patch.object(support, "_engine", return_value=None):
        refusal = support.otel_refusal(_host("Linux", release), _db())
    assert refusal is not None
    assert refusal.status_code == 409
    assert refusal.reason == "unsupported_platform"
    assert refusal.platform


def test_engine_platform_list_wins_over_the_oss_copy():
    engine = SimpleNamespace(SUPPORTED_OTEL_PLATFORMS=("linux_apt",))
    with patch.object(support, "_engine", return_value=engine):
        assert support.supported_otel_platforms() == ("linux_apt",)
        assert support.otel_refusal(_host("OpenBSD", "7.6"), _db()) is not None
    with patch.object(support, "_engine", return_value=SimpleNamespace()):
        assert support.supported_otel_platforms() == support.OSS_OTEL_PLATFORMS


def test_raise_if_otel_unsupported():
    with patch.object(support, "_engine", return_value=None):
        support.raise_if_otel_unsupported(_host("Linux", "Ubuntu 24.04"), _db())
        with pytest.raises(support.PlatformRefusal):
            support.raise_if_otel_unsupported(_host("Linux", "SLES 15.6"), _db())


@pytest.mark.parametrize(
    "host,mechanism,reason",
    [
        (_host("Linux", "Ubuntu 24.04"), "gelf_tcp", None),
        (_host("FreeBSD", "14.2"), "syslog_tcp", None),
        (_host("OpenBSD", "7.6"), None, None),
        (_host("NetBSD", "10.1"), "gelf_tcp", "mechanism_unsupported"),
        (_host("Windows", "11"), "windows_sidecar", None),
        (_host("Windows", "11"), None, None),
        (_host("Windows", "11"), "syslog_udp", "sidecar_required"),
        (_host("macOS", "Sequoia 15.6"), None, "unsupported_platform"),
        (_host("macOS", "Sequoia 15.6"), "syslog_tcp", "unsupported_platform"),
    ],
)
def test_graylog_refusal(host, mechanism, reason):
    refusal = support.graylog_refusal(host, mechanism)
    assert (refusal.reason if refusal else None) == reason


def test_ineligible_reasons_puts_the_unfixable_first():
    checks = {
        "os_supported": False,
        "engine_loaded": False,
        "opentelemetry_installed": False,
        "grafana_enabled": False,
        "agent_privileged": False,
    }
    reason, reasons = _ineligible_reasons(checks, "not on X")
    assert reason == "unsupported_platform"
    assert reasons[0] == "not on X" and len(reasons) == 4
    ok = dict(checks, os_supported=True, engine_loaded=True, grafana_enabled=True)
    ok["agent_privileged"] = True
    assert _ineligible_reasons(ok, None) == (None, [])
    assert _ineligible_reasons(dict(ok, engine_loaded=False), None)[0] == (
        "engine_not_loaded"
    )
