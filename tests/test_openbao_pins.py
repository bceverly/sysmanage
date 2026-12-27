# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Every installer that downloads OpenBAO checks the archive's SHA-256 against a
pin before installing it as root.  The pins are copied into each installer (a
package script runs on a host with no copy of this repository), so these tests
hold every copy to installer/openbao/bao-sha256.txt and to one version.
"""

import hashlib
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PINS = ROOT / "installer" / "openbao" / "bao-sha256.txt"
VERSION = "2.5.4"
HEX = re.compile(r"\b[0-9a-f]{64}\b")

# installer -> the archives it may download (and so must pin).
INSTALLERS = {
    "installer/alpine/sysmanage.post-install": [
        "Linux_x86_64.tar.gz",
        "Linux_arm64.tar.gz",
        "Linux_armv6.tar.gz",
    ],
    "installer/openbsd/files/openbao.rc": [
        "Openbsd_x86_64.tar.gz",
        "Openbsd_arm64.tar.gz",
    ],
    "installer/freebsd/post-install.sh": [
        "Freebsd_x86_64.tar.gz",
        "Freebsd_arm64.tar.gz",
    ],
    "installer/netbsd/+INSTALL": [
        "Netbsd_x86_64.tar.gz",
        "Netbsd_arm64.tar.gz",
    ],
    "installer/macos/postinstall.sh": [
        "Darwin_x86_64.tar.gz",
        "Darwin_arm64.tar.gz",
    ],
    "installer/snap/snapcraft.yaml": ["Linux_x86_64.tar.gz"],
    "installer/windows/create-service.ps1": [
        "Windows_x86_64.zip",
        "Windows_arm64.zip",
    ],
    "scripts/verify-openbao-openbsd.sh": ["Openbsd_x86_64.tar.gz"],
}


VERIFY_SCRIPT = "scripts/verify-openbao-openbsd.sh"  # a dev tool: any version


def _pins():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec = importlib.util.spec_from_file_location(
            "openbao_pins", ROOT / "scripts" / "openbao_pins.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


def test_the_pin_file_covers_one_release():
    pins = _pins().load_pins()
    assert len(pins) >= 20
    for name, digest in pins.items():
        assert VERSION in name, name
        assert HEX.fullmatch(digest), name


def _openbao_text(installer):
    """The installer's text; for the snap, only its openbao part (other
    parts pin their own, unrelated downloads)."""
    text = (ROOT / installer).read_text(encoding="utf-8")
    if installer.endswith("snapcraft.yaml"):
        start = text.index("\n  openbao:\n")
        following = re.search(r"\n  [a-z][\w-]*:\n", text[start + 1 :])
        text = text[start : start + 1 + following.start()]
    return text


@pytest.mark.parametrize("installer", sorted(INSTALLERS))
def test_each_installer_pins_exactly_its_archives(installer):
    text = _openbao_text(installer)
    pins = _pins().load_pins()
    wanted = {pins[f"bao_{VERSION}_{suffix}"] for suffix in INSTALLERS[installer]}
    assert set(HEX.findall(text)) == wanted


@pytest.mark.parametrize("installer", sorted(INSTALLERS))
def test_each_installer_downloads_the_pinned_version(installer):
    text = (ROOT / installer).read_text(encoding="utf-8")
    versions = set(
        re.findall(r"(?:OPENBAO_VERSION|OpenBaoVersion)\s*=\s*\"?([0-9.]+)", text)
    )
    versions |= set(re.findall(r"OPENBAO_VERSION:-\$\{1:-([0-9.]+)", text))
    assert versions == {VERSION}


@pytest.mark.parametrize("installer", sorted(INSTALLERS))
def test_each_installer_refuses_a_mismatch(installer):
    text = (ROOT / installer).read_text(encoding="utf-8")
    assert "does not match" in text or "mismatch" in text or "sha256sum -c" in text


def test_install_openbao_py_installs_only_the_pinned_release():
    text = (ROOT / "scripts" / "install-openbao.py").read_text(encoding="utf-8")
    assert f'_PINNED_VERSION = "v{VERSION}"' in text
    assert "releases/latest" not in text
    assert "digest_matches(file_path, filename)" in text


def test_digest_matches_accepts_only_the_pinned_bytes(tmp_path):
    module = _pins()
    archive = tmp_path / "bao.tgz"
    archive.write_bytes(b"pinned bytes")
    good = {"bao.tgz": hashlib.sha256(b"pinned bytes").hexdigest()}
    good512 = {"bao.tgz": hashlib.sha512(b"pinned bytes").hexdigest()}
    assert module.digest_matches(str(archive), "bao.tgz", pins=good, pins512=good512)
    bad = {"bao.tgz": hashlib.sha256(b"other bytes").hexdigest()}
    assert not module.digest_matches(str(archive), "bao.tgz", pins=bad, pins512=good512)
    assert not module.digest_matches(
        str(archive), "unpinned.tgz", pins=good, pins512=good512
    )


# --- 28.28: our own SHA-512 beside upstream's SHA-256 ------------------------

PINS_512 = ROOT / "installer" / "openbao" / "bao-sha512.txt"
HEX128 = re.compile(r"[0-9a-f]{128}")


def test_the_sha512_file_names_the_same_archives():
    module = _pins()
    pins256 = module.load_pins()
    pins512 = module.load_pins(str(PINS_512))
    assert set(pins512) == set(pins256)
    for name, digest in pins512.items():
        assert HEX128.fullmatch(digest), name


def test_digest_matches_needs_both_digests(tmp_path):
    module = _pins()
    archive = tmp_path / "bao.tgz"
    archive.write_bytes(b"pinned bytes")
    p256 = {"bao.tgz": hashlib.sha256(b"pinned bytes").hexdigest()}
    p512 = {"bao.tgz": hashlib.sha512(b"pinned bytes").hexdigest()}
    assert module.digest_matches(str(archive), "bao.tgz", pins=p256, pins512=p512)
    wrong512 = {"bao.tgz": hashlib.sha512(b"other").hexdigest()}
    assert not module.digest_matches(
        str(archive), "bao.tgz", pins=p256, pins512=wrong512
    )
    assert not module.digest_matches(str(archive), "bao.tgz", pins=p256, pins512={})


def test_the_bundle_builder_checks_both_digests():
    text = (ROOT / "scripts" / "buildAirGapBundle.sh").read_text(encoding="utf-8")
    body = text[text.index("_bao_download() {") :]
    body = body[: body.index("\n}\n")]
    assert 'sha256sum "$dest"' in body and 'sha512sum "$dest"' in body
    assert "bao-sha512.txt" in text


@pytest.mark.parametrize("installer", sorted(set(INSTALLERS) - {VERIFY_SCRIPT}))
def test_each_installer_also_pins_our_sha512(installer):
    """ROADMAP 28.28 (2026-12-26): each installer's embedded copy carries the
    SHA-512 of the same archives too, and checks it."""
    text = _openbao_text(installer)
    pins512 = _pins().load_pins(str(PINS_512))
    wanted = {pins512[f"bao_{VERSION}_{suffix}"] for suffix in INSTALLERS[installer]}
    assert set(HEX128.findall(text)) == wanted
    assert re.search(r"sha512|SHA512", text)


LINUX_HELPER = ROOT / "installer" / "openbao" / "install-openbao-linux.sh"


def _helper_functions():
    """The deb/rpm helper's digest functions alone, to run in sh."""
    text = LINUX_HELPER.read_text(encoding="utf-8")
    start = text.index("sha256_of() {")
    end = text.index("# verify FILE CHECKSUMS")
    return 'say() { echo "$*"; }\nwarn() { echo "$*" >&2; }\n' + text[start:end]


def test_the_linux_helper_embeds_both_digests_of_every_package():
    """ROADMAP 28.28 (2026-12-26): the deb/rpm helper no longer trusts the
    release's own checksums-linux.txt alone."""
    text = LINUX_HELPER.read_text(encoding="utf-8")
    module = _pins()
    pins256 = module.load_pins()
    pins512 = module.load_pins(str(PINS_512))
    packages = sorted(name for name in pins256 if name.startswith("openbao_"))
    assert len(packages) == 12
    for name in packages:
        assert f'{name})\n\t\t\techo "{pins256[name]} {pins512[name]}" ;;' in text


@pytest.mark.skipif(sys.platform == "win32", reason="runs the helper in /bin/sh")
def test_the_linux_helper_refuses_a_pinned_name_with_other_bytes(tmp_path):
    script = tmp_path / "check.sh"
    script.write_text(_helper_functions() + 'check_pins "$1"\n', encoding="utf-8")
    forged = tmp_path / f"openbao_{VERSION}_linux_amd64.deb"
    forged.write_bytes(b"not the release")
    other = tmp_path / "something-else.deb"
    other.write_bytes(b"not pinned")
    refused = subprocess.run(  # noqa: S603 - fixed argv, test files
        ["/bin/sh", str(script), str(forged)], capture_output=True, check=False
    )
    assert refused.returncode == 1
    assert b"CHECKSUM MISMATCH" in refused.stderr
    passed = subprocess.run(  # noqa: S603 - fixed argv, test files
        ["/bin/sh", str(script), str(other)], capture_output=True, check=False
    )
    assert passed.returncode == 0
