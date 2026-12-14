# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Virtualization status per platform with no agent report (28.16 G21/G22):
FreeBSD falls back to bhyve, and a host with no hypervisor says why."""

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.api import child_host_virtualization_status as status


def _session(children=0):
    session = MagicMock()
    session.query.return_value.filter.return_value.count.return_value = children
    return session


def _host(platform, release=""):
    return SimpleNamespace(platform=platform, platform_release=release, os_details=None)


@pytest.mark.parametrize(
    "platform,release,child_type",
    [
        ("FreeBSD", "14.2-RELEASE", "bhyve"),
        ("OpenBSD", "7.9", "vmm"),
    ],
)
def test_a_bsd_host_falls_back_to_its_hypervisor(platform, release, child_type):
    out = status._with_reason(
        _host(platform, release),
        status._infer_virtualization_status(
            _session(), _host(platform, release), "h1", False
        ),
    )
    assert out["supported_types"] == [child_type]
    assert out["capabilities"][child_type]["needs_enable"] is True
    assert out["unsupported_reason"] is None


def test_existing_bhyve_children_mean_it_is_running():
    out = status._infer_virtualization_status(
        _session(children=2), _host("FreeBSD", "14.2-RELEASE"), "h1", False
    )
    assert out["capabilities"]["bhyve"]["running"] is True
    assert out["capabilities"]["bhyve"]["needs_enable"] is False


@pytest.mark.parametrize(
    "platform,release,reason",
    [
        ("macOS", "Sequoia 15.6", status.NO_HYPERVISOR_SUPPORT),
        ("NetBSD", "10.1", status.NO_HYPERVISOR_SUPPORT),
        ("Plan9", "", status.UNKNOWN_PLATFORM),
    ],
)
def test_a_host_with_no_hypervisor_says_why(platform, release, reason):
    host = _host(platform, release)
    out = status._with_reason(
        host, status._infer_virtualization_status(_session(), host, "h1", False)
    )
    assert out["supported_types"] == []
    assert out["unsupported_reason"] == reason


@pytest.mark.parametrize(
    "platform,release,expected",
    [
        ("Linux", "Ubuntu 24.04", ["lxd", "kvm"]),
        ("Linux", "", ["lxd", "kvm"]),
        ("Windows", "11", ["wsl"]),
    ],
)
def test_linux_and_windows_keep_their_types(platform, release, expected):
    out = status._infer_virtualization_status(
        _session(), _host(platform, release), "h1", False
    )
    assert out["supported_types"] == expected
