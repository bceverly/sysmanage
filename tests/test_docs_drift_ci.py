# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The docs' code-made tables are checked in CI (Bryan 2026-12-25).

sysmanage-docs' build_agentcap.py and build_parity.py compare their data with
../sysmanage and ../sysmanage-agent, and skip quietly when one is missing.
os-freshness.yml checks both siblings out, so it runs the docs' matrix check
there and fails on a skip (proven locally 2026-12-26 in the same layout: OK
with both present, a [SKIP] with the agent moved away).
"""

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/os-freshness.yml"


def test_the_weekly_audit_runs_the_docs_drift_check_and_refuses_a_skip():
    job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["os-freshness"]
    steps = {step.get("name"): step for step in job["steps"]}
    checkouts = {
        step["with"].get("repository"): step["with"].get("path")
        for step in job["steps"]
        if str(step.get("uses", "")).startswith("actions/checkout@")
    }
    assert checkouts["bceverly/sysmanage-agent"] == "sysmanage-agent"
    assert checkouts["bceverly/sysmanage-docs"] == "sysmanage-docs"
    run = steps["Check the docs tables made from the code"]["run"]
    assert 'ln -sfn "$GITHUB_WORKSPACE" "$GITHUB_WORKSPACE/sysmanage"' in run
    assert "python scripts/build_matrix.py --check" in run
    assert "grep -q '^\\[SKIP\\]'" in run
    assert 'exit "$status"' in run
