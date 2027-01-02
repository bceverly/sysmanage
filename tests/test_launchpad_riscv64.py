# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""riscv64 is back on the PPA (2027-01-02; off from 2026-12-23, when
Launchpad's riscv64 queue outlasted the time between releases).  debian/rules
refuses to build the riscv64 .deb without riscv64-wheels/, so the upload must
carry them, or every riscv64 build fails ("riscv64-wheels/ is empty",
3.16.1.76 on all three series)."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "build-and-release.yml"


def _launchpad_steps():
    jobs = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    return jobs["deploy-launchpad"]["steps"]


def test_the_launchpad_upload_carries_riscv64_wheels():
    report = next(
        s
        for s in _launchpad_steps()
        if s.get("name") == "Report the riscv64, ppc64le and s390x wheels"
    )
    assert "for arch in riscv64 ppc64le s390x; do" in report["run"]


def test_debian_rules_ships_them_on_riscv64():
    rules = (ROOT / "installer" / "ubuntu" / "debian" / "rules").read_text(
        encoding="utf-8"
    )
    assert "EMULATED_ARCHES := riscv64" in rules
