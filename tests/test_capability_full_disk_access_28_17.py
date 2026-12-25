# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The agent's Full Disk Access report on a Mac (28.17): kept when it is
well formed, dropped (never guessed) otherwise, and outside the limited
rule."""

import pytest

from backend.services.agent_capability_service import normalize_report


def _report(**extra):
    return {"schema_version": 1, "commands": ["get_system_info"], **extra}


@pytest.mark.parametrize("state", ["granted", "denied", "unknown"])
def test_the_states_are_kept_with_the_interpreter(state):
    out = normalize_report(_report(full_disk_access={
        "state": state, "program": "/opt/sysmanage-agent/python/bin/python3.12"}))  # fmt: skip
    assert out["full_disk_access"] == {
        "state": state,
        "program": "/opt/sysmanage-agent/python/bin/python3.12",
    }


@pytest.mark.parametrize(
    "value",
    [None, "denied", {"state": "maybe"}, {"state": ["denied"]}, {"program": "/x"}],
)
def test_an_unreadable_block_is_dropped(value):
    out = normalize_report(_report(full_disk_access=value))
    assert out is not None and "full_disk_access" not in out


@pytest.mark.parametrize(
    "program", ["relative/python", "/bad\npath", "/" + "x" * 600, 42]
)
def test_an_odd_program_path_is_left_out(program):
    out = normalize_report(
        _report(full_disk_access={"state": "denied", "program": program})
    )
    assert out["full_disk_access"] == {"state": "denied"}


def test_an_unhashable_privilege_mode_is_dropped_not_raised():
    out = normalize_report(_report(privilege={"mode": ["root"]}))
    assert out is not None and "privilege" not in out
