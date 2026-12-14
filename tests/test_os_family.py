# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The one OS resolver (ROADMAP 28.16), against what agents really send.

Every Linux row below is a real os-release file's machine-readable fields.
``_agent_report`` turns it into exactly what the agent stores on the host
(sysmanage-agent collection/os_info_collection.py): ``platform_release`` is
NAME with a trailing " Linux" cut off plus VERSION_ID, or the kernel string
when there is no VERSION_ID (Arch); ``os_details`` carries the unstripped
NAME, VERSION_ID and VERSION_CODENAME.  The BSD, macOS and Windows rows are
the agent's own platform / platform_release values.

The synthetic names earlier tests used ("RHEL 9", "Rocky 9") are exactly
what hid the bugs: no agent ever sends them.
"""

import json
from types import SimpleNamespace

import pytest

from backend.services import os_family

# (label, os-release fields, family, distro, version, package manager)
OS_RELEASES = [
    ("ubuntu-22.04", {"NAME": "Ubuntu", "VERSION_ID": "22.04", "ID": "ubuntu",
                      "ID_LIKE": "debian", "VERSION_CODENAME": "jammy"},
     "ubuntu", "ubuntu", "22.04", "apt"),
    ("ubuntu-24.04", {"NAME": "Ubuntu", "VERSION_ID": "24.04", "ID": "ubuntu",
                      "ID_LIKE": "debian", "VERSION_CODENAME": "noble"},
     "ubuntu", "ubuntu", "24.04", "apt"),
    ("ubuntu-26.04", {"NAME": "Ubuntu", "VERSION_ID": "26.04", "ID": "ubuntu",
                      "ID_LIKE": "debian", "VERSION_CODENAME": "resolute"},
     "ubuntu", "ubuntu", "26.04", "apt"),
    ("debian-12", {"NAME": "Debian GNU/Linux", "VERSION_ID": "12", "ID": "debian",
                   "VERSION_CODENAME": "bookworm"},
     "debian", "debian", "12", "apt"),
    ("debian-13", {"NAME": "Debian GNU/Linux", "VERSION_ID": "13", "ID": "debian",
                   "VERSION_CODENAME": "trixie"},
     "debian", "debian", "13", "apt"),
    ("rhel-9", {"NAME": "Red Hat Enterprise Linux", "VERSION_ID": "9.4",
                "ID": "rhel", "ID_LIKE": "fedora"},
     "rhel", "rhel", "9.4", "dnf"),
    ("rhel-10", {"NAME": "Red Hat Enterprise Linux", "VERSION_ID": "10.0",
                 "ID": "rhel", "ID_LIKE": "centos fedora"},
     "rhel", "rhel", "10.0", "dnf"),
    ("rocky-9", {"NAME": "Rocky Linux", "VERSION_ID": "9.5", "ID": "rocky",
                 "ID_LIKE": "rhel centos fedora"},
     "rhel", "rocky", "9.5", "dnf"),
    ("alma-9", {"NAME": "AlmaLinux", "VERSION_ID": "9.5", "ID": "almalinux",
                "ID_LIKE": "rhel centos fedora"},
     "rhel", "almalinux", "9.5", "dnf"),
    ("oracle-9", {"NAME": "Oracle Linux Server", "VERSION_ID": "9.4", "ID": "ol",
                  "ID_LIKE": "fedora"},
     "rhel", "ol", "9.4", "dnf"),
    ("centos-stream-9", {"NAME": "CentOS Stream", "VERSION_ID": "9", "ID": "centos",
                         "ID_LIKE": "rhel fedora"},
     "rhel", "centos", "9", "dnf"),
    ("fedora-41", {"NAME": "Fedora Linux", "VERSION_ID": "41", "ID": "fedora"},
     "fedora", "fedora", "41", "dnf"),
    ("amazon-2023", {"NAME": "Amazon Linux", "VERSION_ID": "2023", "ID": "amzn",
                     "ID_LIKE": "fedora"},
     "amazon", "amzn", "2023", "dnf"),
    ("leap-15.6", {"NAME": "openSUSE Leap", "VERSION_ID": "15.6",
                   "ID": "opensuse-leap", "ID_LIKE": "suse opensuse"},
     "suse", "opensuse-leap", "15.6", "zypper"),
    ("tumbleweed", {"NAME": "openSUSE Tumbleweed", "VERSION_ID": "20241211",
                    "ID": "opensuse-tumbleweed", "ID_LIKE": "opensuse suse"},
     "suse", "opensuse-tumbleweed", "20241211", "zypper"),
    ("sles-15", {"NAME": "SLES", "VERSION_ID": "15.6", "ID": "sles",
                 "ID_LIKE": "suse"},
     "suse", "sles", "15.6", "zypper"),
    ("sles-16", {"NAME": "SUSE Linux Enterprise Server", "VERSION_ID": "16.0",
                 "ID": "sles", "ID_LIKE": "suse"},
     "suse", "sles", "16.0", "zypper"),
    ("alpine-3.21", {"NAME": "Alpine Linux", "VERSION_ID": "3.21.0", "ID": "alpine"},
     "alpine", "alpine", "3.21.0", "apk"),
    ("alpine-3.22", {"NAME": "Alpine Linux", "VERSION_ID": "3.22.2", "ID": "alpine"},
     "alpine", "alpine", "3.22.2", "apk"),
    ("arch", {"NAME": "Arch Linux", "ID": "arch", "BUILD_ID": "rolling"},
     "arch", "arch", "", "pacman"),
]  # fmt: skip

ARCH_KERNEL = "6.12.1-arch1-1"

# (platform, platform_release, os_details, family, version, package manager)
PLATFORMS = [
    ("FreeBSD", "14.2-RELEASE-p1", {"freebsd_version": "14.2-RELEASE-p1"},
     "freebsd", "14.2", "pkg"),
    ("FreeBSD", "15.0-RELEASE", {"freebsd_version": "15.0-RELEASE"},
     "freebsd", "15.0", "pkg"),
    ("OpenBSD", "7.9", {"openbsd_version": "7.9"}, "openbsd", "7.9", "pkg_add"),
    ("OpenBSD", "8.0", {"openbsd_version": "8.0"}, "openbsd", "8.0", "pkg_add"),
    ("NetBSD", "10.1", {"netbsd_version": "10.1"}, "netbsd", "10.1", "pkgin"),
    ("macOS", "Sequoia 15.6", {"mac_version": "15.6.1"}, "macos", "15.6.1", "brew"),
    ("macOS", "Tahoe 26.1", {"mac_version": "26.1"}, "macos", "26.1", "brew"),
    ("Darwin", "24.6.0", {}, "macos", "24.6.0", "brew"),
    ("Windows", "10", {"windows_version": "10"}, "windows", "10", "winget"),
    ("Windows", "11", {"windows_product_name": "Windows 11 Pro"},
     "windows", "11", "winget"),
    ("Windows", "2022Server", {"windows_installation_type": "Server"},
     "windows", "2022Server", "winget"),
]  # fmt: skip


def _agent_report(release: dict, with_ids: bool = False) -> dict:
    """What the agent stores for a Linux host with this os-release."""
    name, version = release.get("NAME", ""), release.get("VERSION_ID", "")
    short = name[:-6] if name.endswith(" Linux") else name
    details = {
        "distribution": name,
        "distribution_version": version,
        "distribution_codename": release.get("VERSION_CODENAME", ""),
    }
    if with_ids:  # an agent that also forwards ID / ID_LIKE
        details["distribution_id"] = release.get("ID", "")
        details["distribution_id_like"] = release.get("ID_LIKE", "")
    return {
        "platform": "Linux",
        "platform_release": f"{short} {version}" if version else ARCH_KERNEL,
        "os_details": json.dumps(details),
    }


@pytest.mark.parametrize("with_ids", [False, True], ids=["agent-today", "with-ids"])
@pytest.mark.parametrize(
    "label,release,family,distro,version,manager",
    OS_RELEASES,
    ids=[row[0] for row in OS_RELEASES],
)
def test_every_linux_distribution_resolves(
    with_ids, label, release, family, distro, version, manager
):
    identity = os_family.resolve(_agent_report(release, with_ids))
    assert (identity.family, identity.distro) == (family, distro), label
    assert identity.version == version
    assert identity.package_manager == manager
    assert identity.is_linux and not identity.is_bsd


@pytest.mark.parametrize(
    "label,release,family,distro,version,manager",
    OS_RELEASES,
    ids=[row[0] for row in OS_RELEASES],
)
def test_platform_release_alone_still_resolves(
    label, release, family, distro, version, manager
):
    """A host row with no os_details (an older agent): the release string."""
    fields = _agent_report(release)
    fields["os_details"] = None
    identity = os_family.resolve(fields)
    assert (identity.family, identity.distro) == (family, distro), label
    assert identity.package_manager == manager


@pytest.mark.parametrize(
    "platform,release,details,family,version,manager",
    PLATFORMS,
    ids=[f"{row[0]}-{row[1]}" for row in PLATFORMS],
)
def test_every_other_platform_resolves(
    platform, release, details, family, version, manager
):
    identity = os_family.resolve(
        {"platform": platform, "platform_release": release, "os_details": details}
    )
    assert identity.family == family
    assert identity.version == version
    assert identity.package_manager == manager
    assert not identity.is_linux
    assert identity.is_bsd == (family in ("freebsd", "openbsd", "netbsd"))


def test_the_strings_the_old_tables_missed():
    """Each of these fell through at least one substring table (audit sec 0)."""
    expected = {
        "Red Hat Enterprise 9.4": "rhel",
        "Rocky 9.5": "rhel",
        "Amazon 2023": "amazon",
        "SLES 15.6": "suse",
        "Alpine 3.21.0": "alpine",
        "Debian GNU/Linux 12": "debian",
        "Oracle Linux Server 9.4": "rhel",
    }
    for release, family in expected.items():
        got = os_family.resolve({"platform": "Linux", "platform_release": release})
        assert got.family == family, release


def test_arch_is_recognized_from_its_kernel_string_alone():
    got = os_family.resolve({"platform": "Linux", "platform_release": ARCH_KERNEL})
    assert got.family == "arch" and got.version == ""


def test_derivatives_resolve_to_their_parent():
    mint = os_family.resolve({"platform": "Linux", "platform_release": "Linux Mint 22"})
    assert (mint.family, mint.distro) == ("ubuntu", "linuxmint")
    pop = os_family.resolve(
        {"platform": "Linux", "os_details": {"distribution_id": "pop",
                                             "distribution_id_like": "ubuntu debian"}}
    )  # fmt: skip
    assert pop.family == "ubuntu"
    unknown_child = os_family.resolve(
        {"platform": "Linux", "os_details": {"distribution_id": "nobara",
                                             "distribution_id_like": "fedora"}}
    )  # fmt: skip
    assert unknown_child.family == "fedora"


def test_old_el_and_amazon_linux_2_use_yum():
    el7 = os_family.resolve({"platform": "Linux", "platform_release": "CentOS 7.9"})
    al2 = os_family.resolve({"platform": "Linux", "platform_release": "Amazon 2"})
    assert el7.package_manager == "yum" and al2.package_manager == "yum"


def test_alpine_runs_openrc_and_the_rest_systemd():
    alpine = os_family.resolve(
        {"platform": "Linux", "platform_release": "Alpine 3.21.0"}
    )
    ubuntu = os_family.resolve(
        {"platform": "Linux", "platform_release": "Ubuntu 24.04"}
    )
    assert alpine.init_system == "openrc" and ubuntu.init_system == "systemd"


def test_unknown_is_unknown_not_a_guess():
    for fields in ({}, {"platform": "Linux", "platform_release": "6.8.0-generic"}):
        got = os_family.resolve(fields)
        assert got.family == "unknown" and got.package_manager is None


def test_legacy_rows_with_the_distro_as_platform():
    got = os_family.resolve({"platform": "Ubuntu", "platform_release": "22.04"})
    assert (got.family, got.version) == ("ubuntu", "22.04")


def test_os_details_may_be_text_a_dict_or_garbage():
    for details in ('{"distribution": "Rocky Linux"}', {"distribution": "Rocky Linux"}):
        assert os_family.resolve(
            {"platform": "Linux", "os_details": details}
        ).distro == ("rocky")
    assert os_family.resolve({"platform": "Linux", "os_details": "{nope"}).family == (
        "unknown"
    )


def test_os_family_reads_an_orm_like_object():
    host = SimpleNamespace(
        platform="Linux", platform_release="Rocky 9.5", os_details=None
    )
    assert os_family.os_family(host).distro == "rocky"
    view = os_family.view(host)
    assert view["family"] == "rhel" and view["is_linux"] is True
    assert view["package_manager"] == "dnf"


def test_settings_keys_find_every_spelling_an_admin_saved():
    rhel = os_family.resolve(
        {"platform": "Linux", "platform_release": "Red Hat Enterprise 9.4"}
    )
    rows = {"RHEL": "clamav", "Linux": "fallback"}
    assert os_family.first_setting(rhel, rows) == "clamav"
    # No RHEL row: the family's, then the platform's.
    assert os_family.first_setting(rhel, {"Linux": "fallback"}) == "fallback"
    rocky = os_family.resolve({"platform": "Linux", "platform_release": "Rocky 9.5"})
    assert os_family.first_setting(rocky, {"Rocky": "a", "RHEL": "b"}) == "a"
    assert os_family.first_setting(rocky, {"rocky linux": "c"}) == "c"
    mac = os_family.resolve({"platform": "macOS", "platform_release": "Sequoia 15.6"})
    assert os_family.first_setting(mac, {"Darwin": "d"}) == "d"


def test_names_do_not_widen_to_the_family():
    """A row saved for "RHEL" is not broadcast to Rocky hosts."""
    rocky = os_family.resolve({"platform": "Linux", "platform_release": "Rocky 9.5"})
    assert os_family.matches_name(rocky, "Rocky Linux")
    assert not os_family.matches_name(rocky, "RHEL")
    debian = os_family.resolve(
        {"platform": "Linux", "platform_release": "Debian GNU/Linux 12"}
    )
    assert os_family.matches_name(debian, "debian")
    assert not os_family.matches_name(debian, "")


def test_from_name_names_labels_the_same_way():
    assert os_family.from_name("rocky").family == "rhel"
    assert os_family.from_name("amzn").family == "amazon"
    assert os_family.from_name("Debian GNU/Linux", "12").version == "12"
    assert os_family.from_name("FreeBSD", "14.2-RELEASE").version == "14.2"
