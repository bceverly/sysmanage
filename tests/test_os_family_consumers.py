# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every server-side OS table now asks the one resolver (ROADMAP 28.16).

Each test drives a consumer with the strings real agents send (see
tests/test_os_family.py for where they come from) and pins the behavior the
parity audit (docs/parity-audit-server.md) found wrong: G2 catalog, G3/G4
antivirus, G5 firewall, G7 OpenTelemetry, G9 Ansible, G10 package-manager
and repository tables, G17 air-gap re-point, the smartmontools and
mirroring matchers, and the host API's ``os_family``.
"""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.api import default_repositories, packages_helpers
from backend.api.enabled_package_managers import get_approved_privileged_hosts_by_os
from backend.services import (
    airgap_repoint_service,
    av_auto_deploy,
    av_plan_builder,
    config_mgmt_plan_builder,
    firewall_plan_builder,
    observability_shim,
    smartmontools_install,
)

ARCH_DETAILS = json.dumps({"distribution": "Arch Linux", "distribution_version": ""})


def _info(release, platform="Linux", details=None):
    return {"platform": platform, "platform_release": release, "os_details": details}


def _host(release, platform="Linux", details=None, **extra):
    return SimpleNamespace(
        platform=platform, platform_release=release, os_details=details, **extra
    )


# --- G2: the catalog summary names a host's OS the way its agent does -------


def test_host_os_is_named_like_its_catalog():
    details = json.dumps({"distribution": "Rocky Linux", "distribution_version": "9.5"})
    assert packages_helpers._parse_host_os("Linux", "Rocky 9.5", details) == (
        "Rocky Linux",
        "9.5",
    )
    # No os_details: split by the resolver's version, not a distro list.
    assert packages_helpers._parse_host_os("Linux", "Red Hat Enterprise 9.4") == (
        "Red Hat Enterprise",
        "9.4",
    )
    assert packages_helpers._parse_host_os("FreeBSD", "14.2-RELEASE") == (
        "FreeBSD",
        "14.2-RELEASE",
    )
    assert packages_helpers._parse_host_os(None, None) == (None, None)


# --- G3: ClamAV layouts ------------------------------------------------------


@pytest.mark.parametrize(
    "release,first_package",
    [
        ("Rocky 9.5", "epel-release"),
        ("AlmaLinux 9.5", "epel-release"),
        ("CentOS Stream 9", "epel-release"),
        ("Oracle Linux Server 9.4", "oracle-epel-release-el9"),
    ],
)
def test_el_clones_turn_on_their_own_epel(release, first_package):
    plan = av_plan_builder.build_deploy_plan(_info(release), "clamav")
    assert plan["packages"][0] == first_package
    assert "clamd" in plan["packages"]


@pytest.mark.parametrize(
    "release", ["Fedora 41", "Amazon 2023", "Red Hat Enterprise 9.4"]
)
def test_no_nonexistent_epel_release(release):
    """Fedora and AL2023 have no EPEL; RHEL has no epel-release by name."""
    plan = av_plan_builder.build_deploy_plan(_info(release), "clamav")
    assert not any("epel" in p for p in plan["packages"])
    assert plan["service_actions"][-1]["service"] == "clamd@scan"


def test_rhel_gets_the_rpm_layout_and_a_note_about_epel():
    plan = av_plan_builder.build_deploy_plan(_info("Red Hat Enterprise 9.4"), "clamav")
    assert plan["files"][0]["path"] == "/etc/clamd.d/scan.conf"
    assert "EPEL" in plan["note"]


def test_alpine_gets_openrc_services_and_its_own_packages():
    plan = av_plan_builder.build_deploy_plan(_info("Alpine 3.21.0"), "clamav")
    assert "freshclam" in plan["packages"]
    services = {a["service"] for a in plan["service_actions"]}
    assert services == {"clamd", "freshclam"}
    # Alpine starts no updater on install: the one-shot fetch runs.
    assert any(c["argv"] == ["freshclam"] for c in plan["commands"])


def test_arch_is_found_by_name_not_by_its_kernel_string():
    plan = av_plan_builder.build_deploy_plan(
        _info("6.12.1-arch1-1", details=ARCH_DETAILS), "clamav"
    )
    assert plan["packages"] == ["clamav"]


def test_debian_layout_is_unchanged():
    plan = av_plan_builder.build_deploy_plan(_info("Ubuntu 24.04"), "clamav")
    assert plan["packages"][:2] == ["clamav", "clamav-daemon"]
    assert plan["commands"] == []


def test_remove_keeps_epel_on_every_clone():
    plan = av_plan_builder.build_remove_plan(_info("Oracle Linux Server 9.4"))
    assert "clamav" in plan["packages_to_remove"]
    assert not any("epel" in p for p in plan["packages_to_remove"])


# --- G4: antivirus defaults ---------------------------------------------------


@pytest.mark.parametrize(
    "release", ["Red Hat Enterprise 9.4", "Amazon 2023", "Alpine 3.21.0"]
)
def test_rhel_amazon_alpine_fall_back_to_the_linux_default(release):
    defaults = {"Ubuntu": "clamav", "Linux": "clamav-linux"}
    assert av_auto_deploy.default_package(_host(release), defaults) == "clamav-linux"


def test_settings_page_names_now_match_hosts():
    """The settings page saves "RHEL" / "Rocky Linux"; the seed "AmazonLinux"."""
    defaults = {"RHEL": "a", "Rocky Linux": "b", "AmazonLinux": "c"}
    assert (
        av_auto_deploy.default_package(_host("Red Hat Enterprise 9.4"), defaults) == "a"
    )
    assert av_auto_deploy.default_package(_host("Rocky 9.5"), defaults) == "b"
    assert av_auto_deploy.default_package(_host("Amazon 2023"), defaults) == "c"
    assert (
        av_auto_deploy.os_name_for_defaults(_host("Red Hat Enterprise 9.4")) == "RHEL"
    )


# --- G5: firewall flavor -----------------------------------------------------


@pytest.mark.parametrize(
    "release,platform,flavor",
    [
        ("Ubuntu 24.04", "Linux", "ufw"),
        ("Debian GNU/Linux 12", "Linux", "ufw"),
        ("Red Hat Enterprise 9.4", "Linux", "firewalld"),
        ("Rocky 9.5", "Linux", "firewalld"),
        ("Amazon 2023", "Linux", "firewalld"),
        ("Fedora 41", "Linux", "firewalld"),
        ("openSUSE Leap 15.6", "Linux", "firewalld"),
        ("SLES 15.6", "Linux", "firewalld"),
        ("Alpine 3.21.0", "Linux", "ufw"),
        ("6.12.1-arch1-1", "Linux", "ufw"),
        ("14.2-RELEASE", "FreeBSD", "pf"),
        ("7.9", "OpenBSD", "pf"),
        ("10.1", "NetBSD", "npf"),
        ("Sequoia 15.6", "macOS", "macos"),
        ("11", "Windows", "windows"),
    ],
)
def test_firewall_flavor_per_os(release, platform, flavor):
    assert firewall_plan_builder.detect_firewall_flavor(platform, release) == flavor


@pytest.mark.parametrize("release", ["Alpine 3.21.0", "6.12.1-arch1-1"])
def test_alpine_and_arch_install_ufw_before_enabling_it(release):
    plan = firewall_plan_builder.build_enable_plan(_info(release))
    assert plan["flavor"] == "ufw" and plan["packages"] == ["ufw"]


def test_ubuntu_enable_plan_installs_nothing():
    plan = firewall_plan_builder.build_enable_plan(_info("Ubuntu 24.04"))
    assert "packages" not in plan


def test_suse_role_ports_use_firewalld():
    plan = firewall_plan_builder.build_apply_role_ports_plan(
        _info("SLES 15.6"), [{"port": 443, "tcp": True, "udp": False}], []
    )
    assert plan["flavor"] == "firewalld"


# --- G7: OpenTelemetry platform token ------------------------------------------


def _db_with_managers(managers):
    db = MagicMock()
    chain = db.query.return_value.filter.return_value.distinct.return_value
    chain.limit.return_value.all.return_value = [(m,) for m in managers]
    return db


def test_otel_maps_current_macs():
    host = _host("Sequoia 15.6", platform="macOS", id="h")
    assert observability_shim._detect_otel_platform(host, _db_with_managers([])) == (
        "macos"
    )


@pytest.mark.parametrize(
    "release,token",
    [
        ("Red Hat Enterprise 9.4", "linux_dnf"),
        ("Amazon 2023", "linux_dnf"),
        ("Debian GNU/Linux 12", "linux_apt"),
    ],
)
def test_otel_fresh_host_uses_the_resolver(release, token):
    host = _host(release, id="h")
    assert (
        observability_shim._detect_otel_platform(host, _db_with_managers([])) == token
    )


@pytest.mark.parametrize("release", ["SLES 15.6", "Alpine 3.21.0", "6.12.1-arch1-1"])
def test_otel_refuses_rather_than_running_apt(release):
    host = _host(release, id="h", details=ARCH_DETAILS if "arch" in release else None)
    assert observability_shim._detect_otel_platform(host, _db_with_managers([])) is None
    assert observability_shim.otel_unsupported_os(host)


def test_otel_supported_hosts_are_not_refused():
    assert observability_shim.otel_unsupported_os(_host("Ubuntu 24.04")) is None


# --- G9: Ansible prerequisite --------------------------------------------------


@pytest.mark.parametrize(
    "release,details,manager",
    [
        ("Red Hat Enterprise 9.4", None, "dnf"),
        ("Oracle Linux Server 9.4", None, "dnf"),
        ("Amazon 2023", None, "dnf"),
        ("6.12.1-arch1-1", ARCH_DETAILS, "pacman"),
        ("SLES 15.6", None, "zypper"),
    ],
)
def test_ansible_install_plan_for_every_family(release, details, manager):
    plan = config_mgmt_plan_builder.build_install_plan(_info(release, details=details))
    assert plan["packages"][0]["manager"] == manager


def test_ansible_unknown_linux_is_still_unsupported():
    assert config_mgmt_plan_builder.build_install_plan(_info("6.8.0-generic")) is None


# --- G10: package-manager and default-repository tables -------------------------


def test_enabled_package_managers_match_the_settings_name():
    hosts = [
        _host("Debian GNU/Linux 12", details='{"distribution": "Debian GNU/Linux"}'),
        _host("Red Hat Enterprise 9.4"),
        _host("Rocky 9.5"),
    ]
    session = MagicMock()
    session.query.return_value.filter.return_value.all.return_value = hosts
    assert get_approved_privileged_hosts_by_os(session, "Debian") == [hosts[0]]
    assert get_approved_privileged_hosts_by_os(session, "RHEL") == [hosts[1]]
    assert get_approved_privileged_hosts_by_os(session, "Rocky Linux") == [hosts[2]]


def test_default_repository_names_match_hosts():
    match = default_repositories.host_matches_os_name
    assert match(_host("Red Hat Enterprise 9.4"), "RHEL")
    assert match(_host("Rocky 9.5"), "Rocky Linux")
    assert match(_host("Ubuntu 25.04"), "Ubuntu 25.04")
    assert not match(_host("Ubuntu 25.04"), "Debian")


# --- G17: air-gap re-point --------------------------------------------------------


@pytest.mark.parametrize("label", ["oracle", "amzn", "rhel", "rocky"])
def test_airgap_repoint_dnf_for_every_el_label(label):
    found = airgap_repoint_service.repoint_plan(label, "http://mirror/x", "9")
    assert found is not None and found[0] == "dnf"


def test_airgap_picks_the_mirror_for_the_hosts_own_distribution():
    rhel_repo = SimpleNamespace(distro="rhel", version="9", repo_url="u1")
    rocky_repo = SimpleNamespace(distro="rocky", version="9", repo_url="u2")
    db = MagicMock()
    db.query.return_value.all.return_value = [rocky_repo, rhel_repo]
    host = _host("Red Hat Enterprise 9.4", platform_version="")
    assert airgap_repoint_service._pick_repo(db, host) is rhel_repo


def test_airgap_matches_a_debian_codename_mirror():
    repo = SimpleNamespace(distro="debian", version="bookworm", repo_url="u")
    db = MagicMock()
    db.query.return_value.all.return_value = [repo]
    details = json.dumps(
        {"distribution": "Debian GNU/Linux", "distribution_version": "12",
         "distribution_codename": "bookworm"}
    )  # fmt: skip
    host = _host("Debian GNU/Linux 12", details=details, platform_version="")
    assert airgap_repoint_service._pick_repo(db, host) is repo


# --- smartmontools and mirror matching ---------------------------------------------


def test_smartmontools_uses_apt_on_debian_by_its_real_name():
    plan = smartmontools_install.build_plan(_host("Debian GNU/Linux 12"))
    assert plan["commands"][0]["argv"][0] == "apt-get"
    assert smartmontools_install.build_plan(_host("Rocky 9.5")) == {
        "packages": ["smartmontools"]
    }


def test_mirror_match_text_carries_the_resolved_name():
    from backend.api import repository_mirroring  # noqa: PLC0415

    text = repository_mirroring._match_text(
        _host("Debian GNU/Linux 12", platform_version="#1 SMP")
    )
    assert "Debian 12" in text


# --- the host API carries the resolved family ----------------------------------


def test_every_host_view_carries_os_family():
    from backend.api import host as host_api  # noqa: PLC0415

    row = _host("Rocky 9.5", platform_version="", machine_architecture="x86_64")
    fields = host_api._hardware_fields(row)
    assert fields["os_family"]["family"] == "rhel"
    assert fields["os_family"]["distro"] == "rocky"
    assert fields["os_family"]["package_manager"] == "dnf"
