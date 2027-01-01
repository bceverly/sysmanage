# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The Windows nginx install is run in CI (2026-12-31).

installer/windows/test-nginx-install.ps1 installs nginx with
install-nginx.ps1, registers it with nssm, starts it and checks 443 / 80.  It
ran only by hand on lab VMs, where both Windows nginx bugs of Phase 28 were
found.  It now runs in the x64 MSI job of build-and-release.yml, with
nssm.exe checked against a pinned SHA-256 and the generated site file
checked against the template first, and its failure holds the release
exactly as the MSI job's own checks do.
"""

import hashlib
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "build-and-release.yml"
WINDOWS = ROOT / "installer" / "windows"
JOB = "build-windows-msi-x64"
STAGE = "Stage nssm.exe and the nginx site file"
RUN = "Acceptance-test the Windows nginx install"


def _jobs():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]


def _steps():
    return _jobs()[JOB]["steps"]


def _step(name):
    return next(s for s in _steps() if s.get("name") == name)


def _names():
    return [s.get("name") for s in _steps()]


def test_the_msi_job_runs_the_nginx_install_test():
    run = _step(RUN)["run"]
    assert re.search(
        r"powershell -ExecutionPolicy Bypass -File "
        r"installer\\windows\\test-nginx-install\.ps1",
        run,
    )
    # A non-zero exit fails the step, and a pass with the serving checks
    # skipped (no openssl) is refused too.
    assert "exit $LASTEXITCODE" in run
    assert "ALL CHECKS PASSED" in run
    assert (WINDOWS / "test-nginx-install.ps1").is_file()
    assert (WINDOWS / "install-nginx.ps1").is_file()


def test_nssm_and_the_site_file_are_staged_before_the_test():
    names = _names()
    assert names.index(STAGE) < names.index(RUN)
    step = _step(STAGE)
    assert "render_nginx_configs.py --check" in step["run"]
    assert "Get-FileHash -Algorithm SHA256" in step["run"]
    # Where the test and install-nginx.ps1 look for them.
    assert (WINDOWS / "nssm" / "nssm.exe").is_file()
    assert (WINDOWS / "sysmanage-nginx.conf").is_file()


def test_the_pinned_nssm_hash_is_the_bundled_binary():
    pinned = _step(STAGE)["env"]["NSSM_SHA256"]
    bundled = hashlib.sha256((WINDOWS / "nssm" / "nssm.exe").read_bytes())
    assert pinned == bundled.hexdigest()


def test_the_log_is_kept_whatever_happens():
    upload = _step("Upload the nginx install test log")
    assert upload["if"] == "${{ always() }}"
    assert "sysmanage-nginx-test.log" in upload["with"]["path"]


def test_it_gates_the_release_like_the_msi_checks():
    """In the MSI job, not a job of its own, so it holds the release exactly
    when the MSI job's checks do -- no more, no less."""
    release = _jobs()["release"]
    assert JOB in release["needs"]
    assert f"needs.{JOB}.result == 'success'" in release["if"]
    assert not _jobs()[JOB].get("continue-on-error")
    assert not _step(RUN).get("continue-on-error")
