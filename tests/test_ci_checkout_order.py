# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A second actions/checkout in a job cleans the work tree (git clean -ffdx).

The backend badge step checked the repository out again before the coverage
uploads ran, which deleted coverage.xml: SonarCloud's artifact upload failed
and Codecov got nothing (2026-12-17).  Steps that upload a file the job made
must come before any later checkout in the same job."""

from pathlib import Path

import yaml

_WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"
_UPLOADERS = ("actions/upload-artifact", "codecov/codecov-action")


def _is_checkout(step):
    """A checkout of the work tree itself; one into its own ``path`` (a
    sibling repository) cleans only that folder."""
    return str(step.get("uses", "")).startswith("actions/checkout") and not (
        step.get("with") or {}
    ).get("path")


def _is_upload(step):
    return str(step.get("uses", "")).startswith(_UPLOADERS)


def test_no_upload_follows_a_second_checkout():
    jobs = yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8"))["jobs"]
    late = []
    for name, job in jobs.items():
        checkouts = 0
        for step in job.get("steps", []):
            if _is_checkout(step):
                checkouts += 1
            elif _is_upload(step) and checkouts > 1:
                late.append(f"{name}: {step.get('name', step['uses'])}")
    assert not late, (
        "These uploads run after a second checkout, which has already deleted "
        "the files they upload.  Move them above that checkout:\n  " + "\n  ".join(late)
    )
