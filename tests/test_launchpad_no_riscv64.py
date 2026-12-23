# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The PPA no longer builds riscv64 (2026-12-23): Launchpad's riscv64 queue
outlasted the time between releases, so every riscv64 build was skipped as
superseded and the PPA stayed on 3.15.  The source upload therefore carries
only the ppc64el and s390x wheels; riscv64 hosts install from
repo.sysmanage.org."""

from pathlib import Path

import yaml

WORKFLOW = (
    Path(__file__).resolve().parent.parent
    / ".github"
    / "workflows"
    / "build-and-release.yml"
)


def _launchpad_steps():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    return jobs["deploy-launchpad"]["steps"]


def test_the_launchpad_upload_carries_no_riscv64_wheels():
    report = next(
        s
        for s in _launchpad_steps()
        if s.get("name") == "Report ppc64le and s390x wheels"
    )
    assert "for arch in ppc64le s390x; do" in report["run"]
    assert "riscv64" not in report["run"]


def test_no_launchpad_step_is_named_for_riscv64():
    names = [s.get("name", "") for s in _launchpad_steps()]
    assert not [n for n in names if "riscv64" in n], names
