# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power (ROADMAP 28.5): an update selection across
hosts is ONE request (so its hosts can be counted), each host with its own
packages, and the threshold never holds a single host."""

import pytest
from pydantic import ValidationError

from backend.api.updates.models import UpdateExecutionRequest, UpdateTarget
from backend.services import fleet_four_eyes


def test_targets_group_by_package_choice_and_keep_each_host_once():
    request = UpdateExecutionRequest(
        targets=[
            UpdateTarget(host_id="a", package_names=["curl"]),
            UpdateTarget(
                host_id="b", package_names=["nginx"], package_managers=["apt"]
            ),
            UpdateTarget(host_id="c", package_names=["curl"]),
            UpdateTarget(host_id="a", package_names=["curl"]),
        ]
    )
    assert request.all_host_ids() == ["a", "b", "c"]
    groups = [
        (g.host_ids, g.package_names, g.package_managers) for g in request.groups()
    ]
    assert groups == [
        (["a", "c"], ["curl"], None),
        (["b"], ["nginx"], ["apt"]),
    ]


def test_the_old_form_is_one_group():
    request = UpdateExecutionRequest(host_ids=["a", "b"], package_names=["vim"])
    assert [g.host_ids for g in request.groups()] == [["a", "b"]]
    assert request.all_host_ids() == ["a", "b"]


def test_an_os_upgrade_names_no_packages():
    request = UpdateExecutionRequest(
        targets=[UpdateTarget(host_id="a", package_managers=["ubuntu-release"])]
    )
    (group,) = request.groups()
    assert group.package_names == [] and group.package_managers == ["ubuntu-release"]
    # The old form without package names (the OS Upgrades page) is accepted.
    assert UpdateExecutionRequest(host_ids=["a"], package_managers=["apt"]).host_ids


def test_a_request_must_name_a_host():
    # Naming no host at all is refused by the route, after its role check, so
    # a user without the role hears 403 before anything about the body.
    assert not UpdateExecutionRequest(package_names=["vim"]).names_a_host()
    assert UpdateExecutionRequest(targets=[{"host_id": "h"}]).names_a_host()
    with pytest.raises(ValidationError):
        UpdateExecutionRequest(host_ids=[], package_names=["vim"])


def test_host_count_and_threshold_clamping():
    assert fleet_four_eyes.host_count(["a", "b", "a"]) == 2
    assert fleet_four_eyes.clamp_hosts("x") == fleet_four_eyes.DEFAULT_HOSTS
    assert fleet_four_eyes.clamp_hosts(0) == 1
    assert fleet_four_eyes.clamp_hosts(10**9) == fleet_four_eyes.MAX_HOSTS


def test_one_host_is_never_held_even_by_an_engine_that_says_so():
    class Eager:  # pylint: disable=too-few-public-methods
        @staticmethod
        def fleet_needs_approval(*_args):
            return True

    assert fleet_four_eyes.needs_approval(Eager(), 1) is False


def test_an_engine_from_before_holds_by_the_same_rule(monkeypatch):
    monkeypatch.setattr(fleet_four_eyes, "enabled", lambda: True)
    monkeypatch.setattr(fleet_four_eyes, "threshold", lambda: 10)
    old = object()
    assert fleet_four_eyes.needs_approval(old, 11) is True
    assert fleet_four_eyes.needs_approval(old, 10) is False


def test_an_answer_that_is_not_true_holds_nothing(monkeypatch):
    class Odd:  # pylint: disable=too-few-public-methods
        @staticmethod
        def fleet_needs_approval(*_args):
            return "yes"

    monkeypatch.setattr(fleet_four_eyes, "enabled", lambda: True)
    assert fleet_four_eyes.needs_approval(Odd(), 50) is False
