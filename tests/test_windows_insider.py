# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A Windows Insider host is flagged on every host view and OS-upgrade row.

Production x13s (2026-12-20): Windows 11 ARM64 on Insider build 26320,
BranchName "Beta", with the policy to leave the program at the next release.
"""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from backend.services import windows_insider


def _host(platform="Windows", **facts):
    return SimpleNamespace(
        id="h1",
        fqdn="x13s.invalid",
        platform=platform,
        os_details=json.dumps(facts),
        is_image_mode=False,
    )


def test_x13s_is_a_beta_insider_leaving_at_the_next_release():
    host = _host(
        windows_insider_channel="Beta",
        windows_manage_preview_builds=1,
        windows_preview_builds_policy=1,
    )
    assert windows_insider.view(host) == {
        "channel": "Beta",
        "preview_builds": True,
        "leaving_at_next_release": True,
    }


@pytest.mark.parametrize(
    "raw,channel,preview",
    [
        ("Dev", "Dev", True),
        ("CanaryChannel", "Canary", True),
        ("ReleasePreview", "Release Preview", False),
        ("SomethingNew", None, True),
    ],
)
def test_channels(raw, channel, preview):
    view = windows_insider.view(_host(windows_insider_channel=raw))
    assert view["channel"] == channel
    assert view["preview_builds"] is preview
    assert view["leaving_at_next_release"] is False


@pytest.mark.parametrize(
    "host",
    [
        _host(),  # a released build: no channel reported
        _host(windows_insider_channel="  "),
        _host("Linux", windows_insider_channel="Beta"),  # never on another OS
        SimpleNamespace(platform="Windows", os_details=None),
        SimpleNamespace(platform=None, os_details="not json"),
    ],
)
def test_not_an_insider(host):
    assert windows_insider.view(host) is None


def test_other_preview_policies_are_not_leaving():
    for manage, value in ((1, 2), (1, 0), (0, 1), ("x", 1)):
        view = windows_insider.view(
            _host(
                windows_insider_channel="Beta",
                windows_manage_preview_builds=manage,
                windows_preview_builds_policy=value,
            )
        )
        assert view["leaving_at_next_release"] is False


def test_every_host_view_carries_it():
    from backend.api import host as host_api  # noqa: PLC0415

    host = _host(windows_insider_channel="Beta")
    host.platform_release = "11"
    assert host_api._hardware_fields(host)["windows_insider"]["channel"] == "Beta"
    linux = _host("Linux")
    linux.platform_release = "24.04"
    assert host_api._hardware_fields(linux)["windows_insider"] is None


def test_os_upgrade_rows_carry_it():
    from unittest.mock import patch  # noqa: PLC0415

    from backend.api.updates import os_upgrade_routes as osr  # noqa: PLC0415

    host = _host(windows_insider_channel="Dev")
    row = SimpleNamespace(
        id="u1",
        host_id=host.id,
        host=host,
        package_name="windows-feature-update",
        current_version="26320",
        available_version="Windows 11 Insider Preview 26400",
        package_manager="windows-upgrade",
        update_type="os",
        requires_reboot=True,
        size_bytes=0,
        discovered_at=datetime(2026, 12, 20),
    )

    class _Query:
        def filter(self, *_a, **_k):
            return self

        def order_by(self, *_a, **_k):
            return self

        def all(self):
            return [row]

    class _Session:
        def query(self, _model):
            return _Query()

        def __call__(self):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    with patch.object(osr, "request_sessionmaker", return_value=_Session()):
        out = osr.get_os_upgrades(host_id=None)
    assert out["os_upgrades"][0]["host_windows_insider"]["channel"] == "Dev"
