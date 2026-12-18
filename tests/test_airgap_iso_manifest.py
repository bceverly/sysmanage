# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The air-gap ISO carries everything a release installs from the network
(ROADMAP 28.35).  Compares, both ways, the install-time downloads that
bundled-components.yaml lists (and the install scripts that fetch) with the
items scripts/buildAirGapBundle.sh records in the ISO's MANIFEST.txt."""

import re
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
AGENT = REPO.parent / "sysmanage-agent"
BUILDER = REPO / "scripts" / "buildAirGapBundle.sh"
INVENTORY = yaml.safe_load(
    (REPO / "bundled-components.yaml").read_text(encoding="utf-8")
)
AIRGAP = INVENTORY["airgap"]
ROOTS = {"server": REPO, "agent": AGENT}

# The scripts that run on the target at install time (build-time scripts
# fetch on the build machine and are covered by the pins check instead).
INSTALL_TIME = {
    "server": [
        "installer/ubuntu/debian/postinst",
        "installer/centos/*.spec",
        "installer/opensuse/*.spec",
        "installer/alpine/*.post-install",
        "installer/freebsd/post-install.sh",
        "installer/netbsd/+INSTALL",
        "installer/openbsd/files/*.rc",
        "installer/openbsd/pkg/MESSAGE",
        "installer/macos/*postinstall.sh",
        "installer/openbao/install-openbao-linux.sh",
        "installer/python/install-python-linux.sh",
        "installer/windows/check-python.ps1",
        "installer/windows/create-service.ps1",
        "installer/windows/install*.ps1",
    ],
    "agent": [
        "installer/ubuntu/debian/postinst",
        "installer/centos/*.spec",
        "installer/opensuse/*.spec",
        "installer/alpine/*.post-install",
        "installer/freebsd/*.sh",
        "installer/netbsd/+INSTALL",
        "installer/openbsd/files/*.rc",
        "installer/macos-python/install-python-macos.sh",
        "installer/python/venv-python.sh",
        "installer/windows/check-python.ps1",
        "installer/windows/install*.ps1",
    ],
}

FETCH = re.compile(
    r"\b(?:curl|wget)\b.*(?:https?://|\$\{?[A-Za-z_]*(?:URL|_u)\b)"
    r"|\bfetch\s+-o|\bftp\s+-o|Invoke-WebRequest|DownloadFile|Start-BitsTransfer"
    r"|\bpip3?\s+install\b|-m\s+pip\s+install\b|\bpkg\s+install\b|\bbrew\s+install\b"
)
NOT_A_FETCH = re.compile(r"--no-index|^\s*(?:#|echo|say|Write-Log|Write-Host|%)")


def builder_ids():
    """Every ID the builder records with `_manifest ID ...`."""
    text = BUILDER.read_text(encoding="utf-8")
    calls = re.findall(r"\b_manifest\s+([a-z][a-z0-9-]+)\s", text)
    return set(calls)


def fetching_files(product):
    """Install-time files of the product that fetch from the network."""
    root = ROOTS[product]
    found = set()
    for pattern in INSTALL_TIME[product]:
        for path in sorted(root.glob(pattern)):
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            if any(
                FETCH.search(line) and not NOT_A_FETCH.search(line) for line in lines
            ):
                found.add(path.relative_to(root).as_posix())
    return found


def test_builder_records_exactly_the_inventory_items():
    listed = {item["id"] for item in AIRGAP["iso_items"]}
    recorded = builder_ids()
    assert recorded - listed == set(), (
        f"buildAirGapBundle.sh records {sorted(recorded - listed)}, which "
        "bundled-components.yaml airgap.iso_items does not list: add them there."
    )
    assert listed - recorded == set(), (
        f"bundled-components.yaml lists ISO items {sorted(listed - recorded)} that "
        "buildAirGapBundle.sh never stages (no `_manifest ID` line): stage them, or "
        "move their downloads to gap."
    )


def test_every_download_is_carried_or_explained():
    items = {item["id"] for item in AIRGAP["iso_items"]}
    for download in AIRGAP["install_downloads"]:
        ways = [k for k in ("iso", "gap", "not_needed") if download.get(k)]
        assert (
            len(ways) == 1
        ), f"{download['id']}: give exactly one of iso / gap / not_needed"
        if download.get("iso"):
            assert (
                download["iso"] in items
            ), f"{download['id']}: iso {download['iso']} is not an iso_items id"
        assert download.get("product") in ("server", "agent"), download["id"]


def test_every_iso_item_carries_a_download():
    used = {d.get("iso") for d in AIRGAP["install_downloads"]}
    for item in AIRGAP["iso_items"]:
        assert item.get("base") or item["id"] in used, (
            f"ISO item {item['id']} carries no install-time download: list the "
            "download it serves, mark it base, or stop staging it."
        )


@pytest.mark.parametrize("product", ["server", "agent"])
def test_every_fetching_install_script_is_listed(product):
    if not ROOTS[product].is_dir():
        pytest.skip(f"{product} checkout not present")
    listed = set()
    for download in AIRGAP["install_downloads"]:
        if download["product"] == product:
            listed |= set(download.get("fetched_by") or [])
    missing = fetching_files(product) - listed
    assert not missing, (
        f"{product} install-time scripts fetch from the network but no "
        f"airgap.install_downloads entry names them: {sorted(missing)}.  Add the "
        "download with the ISO item that carries it (or a gap)."
    )


@pytest.mark.parametrize("product", ["server", "agent"])
def test_fetched_by_files_exist(product):
    if not ROOTS[product].is_dir():
        pytest.skip(f"{product} checkout not present")
    for download in AIRGAP["install_downloads"]:
        if download["product"] != product:
            continue
        for rel in download.get("fetched_by") or []:
            assert (
                ROOTS[product] / rel
            ).is_file(), f"{download['id']}: {rel} does not exist"


def test_agent_python_deb_staged_only_below_openssl_35():
    """sysmanage-agent installs sysmanage-agent-python only where the
    release's OpenSSL is older than 3.5: the builder stages it under that
    test, from the Debian / Ubuntu builders, which cover every release the
    inventory says needs it."""
    text = BUILDER.read_text(encoding="utf-8")
    blocks = re.findall(
        r"grep -q sysmanage-agent-python.*?dpkg --compare-versions \"\$SSLV\" lt 3\.5.*?"
        r"apt-deps/sysmanage-agent-python_amd64\.deb",
        text,
        re.S,
    )
    assert (
        len(blocks) == 2
    ), "both the Ubuntu and the Debian builder must stage it conditionally"
    entry = next(c for c in INVENTORY["components"] if c["id"] == "agent-python-deb")
    for need in entry["needed_by"]:
        assert need.split()[0] in ("ubuntu", "debian"), need


def test_scan_sees_a_known_fetch():
    """The scan is not blind: the server's OpenBAO installer fetches."""
    assert "installer/openbao/install-openbao-linux.sh" in fetching_files(
        "server"
    ) or "installer/alpine/sysmanage.post-install" in fetching_files("server")
