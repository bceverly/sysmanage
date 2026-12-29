# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The macOS Full Disk Access profile (28.17): a PPPC payload granting
SystemPolicyAllFiles to restate and the agent's Python by path plus code
requirement (identifier + Team ID), the same bytes on every server, and the
release's signed copy served when installed."""

import os
import plistlib
import subprocess  # nosec B404
import sys
from pathlib import Path

from backend.api import macos_full_disk_access as api
from backend.services import macos_fda_profile as fda

REPO = Path(__file__).resolve().parents[2]


def _grants():
    profile = plistlib.loads(fda.unsigned_profile())
    (policy,) = profile["PayloadContent"]
    return profile, policy, policy["Services"]["SystemPolicyAllFiles"]


def test_the_profile_grants_both_programs_by_requirement():
    profile, policy, grants = _grants()
    assert profile["PayloadType"] == "Configuration"
    assert profile["PayloadScope"] == "System"
    assert policy["PayloadType"] == "com.apple.TCC.configuration-profile-policy"
    by_path = {g["Identifier"]: g for g in grants}
    assert set(by_path) == {
        "/usr/local/sbin/restate",
        "/opt/sysmanage-agent/python/bin/python3.12",
    }
    for grant in grants:
        assert grant["IdentifierType"] == "path"
        assert grant["Authorization"] == "Allow" and grant["Allowed"] is True
        assert grant["CodeRequirement"].endswith(
            'anchor apple generic and certificate leaf[subject.OU] = "M2M9W5M6KG"'
        )
    assert by_path["/usr/local/sbin/restate"]["CodeRequirement"].startswith(
        'identifier "restate" '
    )
    assert by_path["/opt/sysmanage-agent/python/bin/python3.12"][
        "CodeRequirement"
    ].startswith('identifier "org.sysmanage.agent.python" ')


def test_the_profile_is_the_same_bytes_every_time():
    assert fda.unsigned_profile() == fda.unsigned_profile()
    profile, policy, _ = _grants()
    assert profile["PayloadUUID"] != policy["PayloadUUID"]


def test_the_signed_copy_is_served_when_installed(tmp_path):
    signed = tmp_path / "p.mobileconfig"
    assert fda.profile(str(signed)) == {
        "content": fda.unsigned_profile(),
        "signed": False,
    }
    signed.write_bytes(b"\x30\x82\x01\x00cms")
    assert fda.profile(str(signed)) == {
        "content": b"\x30\x82\x01\x00cms",
        "signed": True,
    }


def test_a_file_that_is_not_a_signed_profile_is_ignored(tmp_path):
    plain = tmp_path / "plain"
    plain.write_bytes(fda.unsigned_profile())  # XML, not CMS
    assert fda.signed_profile(str(plain)) is None
    big = tmp_path / "big"
    big.write_bytes(b"\x30" + b"x" * fda.MAX_SIGNED_BYTES)
    assert fda.signed_profile(str(big)) is None
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    assert fda.signed_profile(str(empty)) is None
    assert fda.signed_profile(str(tmp_path)) is None


def test_the_release_job_can_write_it_with_the_stdlib_alone(tmp_path):
    out = tmp_path / "unsigned.mobileconfig"
    done = subprocess.run(  # nosec B603  # our own script
        [sys.executable, "-I", str(REPO / "backend/services/macos_fda_profile.py"),
         "--write", str(out)],
        capture_output=True, text=True, check=False, timeout=60,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert out.read_bytes() == fda.unsigned_profile()


def test_the_cli_writes_only_a_mobileconfig_file(tmp_path):
    def run(target):
        return subprocess.run(  # nosec B603  # our own script
            [sys.executable, "-I", str(REPO / "backend/services/macos_fda_profile.py"),
             "--write", str(target)],
            capture_output=True, text=True, check=False, timeout=60,
        )  # fmt: skip

    assert run(tmp_path / "x.txt").returncode != 0
    assert run(tmp_path / "missing" / "x.mobileconfig").returncode != 0
    real = tmp_path / "real.mobileconfig"
    real.write_bytes(b"old")
    link = tmp_path / "link.mobileconfig"
    link.symlink_to(real)
    assert run(link).returncode != 0 and real.read_bytes() == b"old"


def test_the_cli_writes_only_under_the_current_or_a_temporary_directory(tmp_path):
    """A path that resolves outside the current directory, the temporary
    directory and $RUNNER_TEMP is refused, ``..`` included (SonarQube: path
    traversal through the CLI argument)."""
    work, temp, runner, outside = (tmp_path / n for n in ("work", "t", "r", "out"))
    for folder in (work, temp, runner, outside):
        folder.mkdir()

    def run(target, **extra):
        env = {k: v for k, v in os.environ.items() if k != "RUNNER_TEMP"}
        env.update(TMPDIR=str(temp), **extra)
        return subprocess.run(  # nosec B603  # our own script
            [sys.executable, "-I", str(REPO / "backend/services/macos_fda_profile.py"),
             "--write", str(target)],
            capture_output=True, text=True, check=False, timeout=60, cwd=work, env=env,
        )  # fmt: skip

    assert run(outside / "x.mobileconfig").returncode != 0
    assert run(work / ".." / "out" / "x.mobileconfig").returncode != 0
    assert not (outside / "x.mobileconfig").exists()
    for allowed in (work / "a.mobileconfig", temp / "b.mobileconfig"):
        assert run(allowed).returncode == 0
        assert allowed.read_bytes() == fda.unsigned_profile()
    assert run(runner / "c.mobileconfig", RUNNER_TEMP=str(runner)).returncode == 0


def test_download_is_an_attachment_that_says_whether_it_is_signed(monkeypatch):
    monkeypatch.setattr(fda, "SIGNED_PROFILE", "/nonexistent/profile")
    answer = api.download_profile(None)
    assert answer.media_type == "application/x-apple-aspen-config"
    assert answer.headers["content-disposition"] == (
        'attachment; filename="SysManage-Full-Disk-Access.mobileconfig"'
    )
    assert answer.headers["x-sysmanage-profile-signed"] == "false"
    assert answer.body == fda.unsigned_profile()


def test_info_lists_the_programs_without_prose(monkeypatch):
    monkeypatch.setattr(fda, "signed_profile", lambda path=None: b"0")
    info = api.profile_info(None)
    assert info["signed"] is True and info["team_id"] == "M2M9W5M6KG"
    assert [p["identifier"] for p in info["programs"]] == [
        "restate",
        "org.sysmanage.agent.python",
    ]
    assert all("why" not in p for p in info["programs"])


def test_the_routes_are_mounted_under_the_backups_router():
    from backend.api import backups_equip  # pylint: disable=import-outside-toplevel

    paths = {getattr(r, "path", "") for r in backups_equip.router.routes}
    assert "/macos/full-disk-access-profile" in paths
    assert "/macos/full-disk-access-profile/info" in paths
