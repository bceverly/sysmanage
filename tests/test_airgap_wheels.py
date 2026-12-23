# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The Windows and macOS wheel sets the air-gap media carry
(scripts/airgap_wheels.py, ROADMAP 28.35).  No network: pip is a fake."""

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import airgap_wheels as aw  # noqa: E402  # pylint: disable=wrong-import-position

REPO = Path(__file__).resolve().parent.parent
BUILDER = REPO / "scripts" / "buildAirGapBundle.sh"


def _pair(data: bytes):
    return hashlib.sha256(data).hexdigest(), hashlib.sha512(data).hexdigest()


def _entries(**files):
    """{(name, version): entry} for wheel files named ``name-version-...``."""
    out = {}
    for filename, (data, marker) in files.items():
        name, version = filename.split("-")[:2]
        out[(name, version)] = {"marker": marker, "pairs": [_pair(data)]}
    return out


def test_markers_are_evaluated_for_the_target_not_the_build_host():
    entries = {
        ("pywin32", "311"): {"marker": "sys_platform == 'win32'", "pairs": []},
        ("uvloop", "0.22"): {"marker": "sys_platform != 'win32'", "pairs": []},
        ("pyobjc", "11"): {"marker": "sys_platform == 'darwin'", "pairs": []},
        ("yaml", "6"): {"marker": "", "pairs": []},
        ("old", "1"): {"marker": "python_version < '3.11'", "pairs": []},
        ("arm", "1"): {"marker": "platform_machine == 'ARM64'", "pairs": []},
    }
    win = aw.select(entries, aw.environment("windows-x64", "3.12.16"))
    assert sorted(name for name, _ in win) == ["pywin32", "yaml"]
    arm = aw.select(entries, aw.environment("windows-arm64", "3.12.16"))
    assert sorted(name for name, _ in arm) == ["arm", "pywin32", "yaml"]
    mac = aw.select(entries, aw.environment("macos-arm64", "3.12.16"))
    assert sorted(name for name, _ in mac) == ["pyobjc", "uvloop", "yaml"]


def test_platform_tags():
    assert aw.platform_tags("windows-x64") == ["win_amd64"]
    assert aw.platform_tags("windows-arm64") == ["win_arm64"]
    mac = aw.platform_tags("macos-arm64")
    assert mac[0] == "macosx_15_0_arm64" and "macosx_11_0_arm64" in mac
    assert all("x86_64" not in tag for tag in mac)
    assert "macosx_15_0_x86_64" in aw.platform_tags("macos-x86_64")


def test_lock_text_keeps_both_digests_and_drops_markers():
    entries = _entries(
        **{"pkg-1.0-py3-none-any.whl": (b"x", "sys_platform == 'win32'")}
    )
    text = aw.lock_text(entries)
    sha256, sha512 = _pair(b"x")
    assert text.startswith("pkg==1.0 \\\n")
    assert f"--hash=sha256:{sha256}" in text and f"--hash=sha512:{sha512}" in text
    assert "sys_platform" not in text


def test_pip_command_is_hash_pinned_binary_only_for_the_target():
    argv = aw.pip_command(Path("l.txt"), Path("d"), "windows-arm64", "3.12.16")
    assert argv[1:4] == ["-m", "pip", "download"]
    for flag in ("--no-deps", "--require-hashes", "--only-binary=:all:"):
        assert flag in argv
    assert argv[argv.index("--python-version") + 1] == "3.12"
    assert argv[argv.index("--platform") + 1] == "win_arm64"
    abis = [argv[i + 1] for i, a in enumerate(argv) if a == "--abi"]
    assert abis == ["cp312", "abi3", "none"]


def test_one_project_without_a_wheel_does_not_cost_the_rest(tmp_path):
    entries = _entries(
        **{
            "good-1.0-py3-none-any.whl": (b"good", ""),
            "nowheel-2.0-py3-none-any.whl": (b"x", ""),
        }
    )
    calls = []

    def run(argv):
        lock = Path(argv[argv.index("-r") + 1]).read_text(encoding="utf-8")
        calls.append(lock)
        if "nowheel" in lock:
            return False  # pip refuses the lot
        (tmp_path / "good-1.0-py3-none-any.whl").write_bytes(b"good")
        return True

    missing = aw.download(entries, tmp_path, "windows-x64", "3.12.16", run=run)
    assert missing == ["nowheel==2.0"]
    assert len(calls) == 3  # all at once, then one at a time


def test_download_writes_missing_and_verifies_both_digests(tmp_path, monkeypatch):
    lock = tmp_path / "requirements-lock.txt"
    sha256, sha512 = _pair(b"good")
    other256, other512 = _pair(b"other")
    lock.write_text(
        "good==1.0 \\\n"
        f"    --hash=sha256:{sha256} \\\n    --hash=sha512:{sha512}\n"
        "gone==2.0 ; sys_platform == 'darwin' \\\n"
        f"    --hash=sha256:{other256} \\\n    --hash=sha512:{other512}\n",
        encoding="utf-8",
    )
    dest = tmp_path / "wheels"

    def fake(wanted, folder, target, python):
        assert sorted(name for name, _ in wanted) == ["gone", "good"]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "good-1.0-py3-none-any.whl").write_bytes(b"good")
        return ["gone==2.0"]

    monkeypatch.setattr(aw, "download", fake)
    argv = ["download", str(lock), str(dest), "--target", "macos-arm64"]
    assert aw.main(argv + ["--python", "3.12.16"]) == 0
    assert (dest / "MISSING.txt").read_text(encoding="utf-8") == "gone==2.0\n"

    def tampered(wanted, folder, target, python):
        (folder / "good-1.0-py3-none-any.whl").write_bytes(b"not the pinned bytes")
        return []

    monkeypatch.setattr(aw, "download", tampered)
    assert aw.main(argv + ["--python", "3.12.16"]) == 1
    assert not (dest / "MISSING.txt").exists()


def test_no_wheel_at_all_fails(tmp_path, monkeypatch):
    lock = tmp_path / "lock.txt"
    sha256, sha512 = _pair(b"a")
    lock.write_text(
        f"a==1 \\\n    --hash=sha256:{sha256} \\\n    --hash=sha512:{sha512}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(aw, "download", lambda *args: ["a==1"])
    argv = ["download", str(lock), str(tmp_path / "w"), "--target", "windows-x64"]
    assert aw.main(argv + ["--python", "3.12.16"]) == 1


def test_the_builder_stages_the_wheel_sets_and_the_windows_installer():
    text = BUILDER.read_text(encoding="utf-8")
    assert '"$SCRIPT_DIR/airgap_wheels.py" download' in text
    assert "_manifest windows-wheels windows" in text
    assert "_manifest macos-wheels macos" in text
    assert "_manifest vcredist-windows windows" in text
    assert "installer/airgap-bundle/install-windows.ps1" in text
    # The release's own lock (its tag), not whatever the checkout holds.
    assert "raw.githubusercontent.com/${repo}/${tag}/${rel}" in text
    # macOS install.sh: the wheel set beside the pinned Python, removed after.
    assert 'sudo cp -R "\\$WHEELS" "\\$BASE/wheels"' in text
    assert text.count('sudo rm -rf "\\$BASE/wheels"') == 2


@pytest.mark.parametrize(
    "name,folder",
    [
        ("installer/macos/postinstall.sh", "/usr/local/lib/sysmanage/installer/wheels"),
    ],
)
def test_the_macos_postinstall_takes_the_media_wheels(name, folder):
    text = (REPO / name).read_text(encoding="utf-8")
    assert f"MEDIA_WHEELS={folder}" in text
    assert 'SOURCE="--no-index --find-links $MEDIA_WHEELS"' in text
    assert "--require-hashes $SOURCE -d" in text


def test_the_windows_media_installer_checks_the_runtime_signature():
    text = (REPO / "installer/airgap-bundle/install-windows.ps1").read_text(
        encoding="utf-8"
    )
    assert "Get-AuthenticodeSignature" in text
    assert '"*O=Microsoft Corporation*"' in text
    assert 'Join-Path $InstallDir "wheels"' in text
    assert 'Join-Path $Media "openbao\\bao.exe"' in text
    assert "Invoke-WebRequest" not in text and "DownloadFile" not in text


def test_the_builder_stages_the_selfbuilt_intel_wheels():
    """Intel Macs (2026-12-23): the release's self-built x86_64 wheels go
    into wheels-x86_64 only through airgap_wheels.py selfbuilt (published
    digests, the record's locked source archive), each in the MANIFEST."""
    text = BUILDER.read_text(encoding="utf-8")
    assert '[[ "$target" == macos-x86_64 && -f "$dest/MISSING.txt" ]]' in text
    assert 'airgap_wheels.py" selfbuilt' in text
    assert "_manifest macos-selfbuilt-wheels macos" in text
    assert "MACOS_SELFBUILT_WHEELS" in text
    assert "macos-x86_64-wheels[.]json)([.]sha(256|512))?$" in text
