# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""Windows checks downloads against SHA-512 as well as SHA-256 (ROADMAP
28.28, "SHA-512 across the board").

* install.ps1: pip's --require-hashes accepts a file matching either digest
  the lock lists, so the files are fetched into one folder, held to BOTH by
  requirements_lock.py verify, and installed from that folder alone (run in
  PowerShell 7: installs; a lock with altered SHA-512s is refused).
* The first-boot snippet (backend/services/first_boot_snippets.py) checks
  every checksum the mirror publishes for the agent MSI (see
  tests/test_first_boot_snippets.py for the local-mirror runs).
* The release notes tell Windows users to check the .sha512."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "installer" / "windows" / "install.ps1"
WXS = ROOT / "installer" / "windows" / "sysmanage.wxs"


def _text(path):
    return path.read_text(encoding="utf-8")


def test_the_msi_carries_the_lock_tool():
    assert 'Source="..\\..\\scripts\\requirements_lock.py"' in _text(WXS)


def test_install_downloads_verifies_then_installs_offline():
    text = _text(INSTALL)
    download = text.index(
        "& $VenvPython -m pip download --require-hashes @PipSourceArgs -d $PinnedDir"
    )
    verify = text.index(
        "& $VenvPython -I $LockTool verify $PinnedDir $RequirementsFile"
    )
    install = text.index(
        "& $VenvPython -m pip install --require-hashes --no-index --find-links $PinnedDir"
    )
    assert download < verify < install
    assert 'throw "Failed to verify dependencies"' in text[verify:install]


def test_no_pip_install_from_an_index():
    lines = [line for line in _text(INSTALL).splitlines() if "-m pip install" in line]
    assert lines
    assert all("--no-index --find-links $PinnedDir" in line for line in lines), lines


def test_the_release_notes_verify_sha512():
    workflow = _text(ROOT / ".github" / "workflows" / "build-and-release.yml")
    start = workflow.index("          ## Checksum Verification")
    notes = workflow[start : workflow.index("## Software Bill of Materials", start)]
    for command in (
        "sha512sum -c",
        "shasum -a 512 -c",
        "-Algorithm SHA512",
        "sha512 -q",
        "sha512 -c",
    ):
        assert command in notes, command
    assert "sha256sum -c" not in notes and "SHA256)" not in notes


def test_the_compose_bundle_carries_a_sha512():
    workflow = _text(ROOT / ".github" / "workflows" / "build-and-release.yml")
    assert 'sha512sum "sysmanage-compose-$VERSION.tar.gz" >' in workflow
