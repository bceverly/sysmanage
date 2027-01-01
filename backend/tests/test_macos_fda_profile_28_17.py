# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The macOS Full Disk Access profile (28.17): a PPPC payload granting
SystemPolicyAllFiles to restate and the agent's Python by path plus code
requirement (identifier + Team ID), the same bytes on every server, and the
release's signed copy served when installed."""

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
        'identifier "com.github.bceverly.restate.restate" '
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
    blob = b"\x30\x82\x01\x00cms" + fda.unsigned_profile() + b"sig"
    signed.write_bytes(blob)
    assert fda.profile(str(signed)) == {
        "content": blob,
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
    with open(out, "wb") as handle:
        done = subprocess.run(  # nosec B603  # our own script
            [sys.executable, "-I", str(REPO / "backend/services/macos_fda_profile.py")],
            stdout=handle, stderr=subprocess.PIPE, check=False, timeout=60,
        )  # fmt: skip
    assert done.returncode == 0, done.stderr
    assert out.read_bytes() == fda.unsigned_profile()


def test_the_cli_takes_no_path_to_write():
    """No argument names a file (SonarQube path traversal): --write is
    refused, and nothing but the profile goes to stdout."""
    script = str(REPO / "backend/services/macos_fda_profile.py")
    refused = subprocess.run(  # nosec B603  # our own script
        [sys.executable, "-I", script, "--write", "x.mobileconfig"],
        capture_output=True, check=False, timeout=60,
    )  # fmt: skip
    assert refused.returncode != 0 and refused.stdout == b""


def test_the_release_job_redirects_the_profile_into_the_file_it_signs():
    workflow = (REPO / ".github/workflows/build-and-release.yml").read_text()
    assert "macos_fda_profile.py --write" not in workflow
    assert 'macos_fda_profile.py > "$RUNNER_TEMP/fda-unsigned.mobileconfig"' in workflow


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
        "com.github.bceverly.restate.restate",
        "org.sysmanage.agent.python",
    ]
    assert all("why" not in p for p in info["programs"])


def test_the_routes_are_mounted_under_the_backups_router():
    from backend.api import backups_equip  # pylint: disable=import-outside-toplevel

    paths = {getattr(r, "path", "") for r in backups_equip.router.routes}
    assert "/macos/full-disk-access-profile" in paths
    assert "/macos/full-disk-access-profile/info" in paths


def test_a_signed_copy_of_another_releases_profile_is_not_served(tmp_path):
    """A stale signed copy (an older profile naming restate by its file
    name, which restate's real signature fails) falls back to this one."""
    stale = fda.unsigned_profile().replace(
        b"com.github.bceverly.restate.restate", b"restate"
    )
    signed = tmp_path / "p.mobileconfig"
    signed.write_bytes(b"\x30\x82\x01\x00cms" + stale + b"sig")
    assert fda.signed_profile(str(signed)) is None
    assert fda.profile(str(signed))["signed"] is False


def test_restates_requirement_names_its_signing_identifier():
    """macbookair, restate 6.0.0.15: codesign -R with identifier "restate"
    fails (exit 3); with com.github.bceverly.restate.restate it passes."""
    restate = fda.programs()[0]
    assert restate["path"] == "/usr/local/sbin/restate"
    assert restate["requirement"] == (
        'identifier "com.github.bceverly.restate.restate" and anchor apple '
        'generic and certificate leaf[subject.OU] = "M2M9W5M6KG"'
    )
