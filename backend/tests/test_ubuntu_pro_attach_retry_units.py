# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A failed Ubuntu Pro attach (2026-12-28): the pure rules.  When an
automatic attach is due, how the agent's error is kept, what a host view
shows, and that attach results are routed to the recorder at all."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from backend.api import message_handlers_results as results
from backend.services import ubuntu_pro_auto_attach as auto

NOW = datetime(2026, 12, 28, 12, 0, 0)


def _host(failed_hours_ago=None, attempted_hours_ago=None, error=None):
    def ago(hours):
        return None if hours is None else NOW - timedelta(hours=hours)

    return SimpleNamespace(
        ubuntu_pro_attach_failed_at=ago(failed_hours_ago),
        ubuntu_pro_auto_attach_at=ago(attempted_hours_ago),
        ubuntu_pro_attach_error=error,
    )


def test_the_first_automatic_attach_is_due_once():
    assert auto._due(_host(), NOW)  # pylint: disable=protected-access
    assert not auto._due(  # pylint: disable=protected-access
        _host(attempted_hours_ago=100), NOW
    )


@pytest.mark.parametrize(
    "failed,attempted,due",
    [
        (23, 23, False),  # failed 23 hours ago: not yet
        (25, 25, True),  # 25 hours: once
        (25, 6, False),  # retried 6 hours ago, answer not in yet: not again
        (24, 24, True),  # exactly a day
        (25, None, True),  # a failed manual attach, never one of ours
        (1, None, False),  # ... that failed an hour ago
    ],
)
def test_a_failed_attach_is_retried_once_a_day_at_most(failed, attempted, due):
    host = _host(failed_hours_ago=failed, attempted_hours_ago=attempted)
    assert auto._due(host, NOW) is due  # pylint: disable=protected-access


def test_a_detached_host_with_no_failure_is_left_alone():
    host = _host(attempted_hours_ago=24 * 30)
    assert not auto._due(host, NOW)  # pylint: disable=protected-access


def test_the_error_is_the_agents_own_bounded():
    error_text = auto._error_text  # pylint: disable=protected-access
    assert error_text({"error": " boom "}, {}) == "boom"
    assert error_text({}, {"error": "bad token"}) == "bad token"
    assert error_text({}, {"output": "timed out"}) == "timed out"
    assert error_text({}, None) is None
    assert error_text({"error": "   "}, {}) is None
    assert len(error_text({"error": "e" * 5000}, {})) == auto.ERROR_MAX


def test_failure_fields_show_a_failure_in_utc_and_nothing_otherwise():
    assert auto.failure_fields(_host(failed_hours_ago=0, error="boom")) == {
        "ubuntu_pro_attach_failed_at": "2026-12-28T12:00:00+00:00",
        "ubuntu_pro_attach_error": "boom",
    }
    # An error left over without a failure time is not shown.
    assert auto.failure_fields(_host(error="stale")) == {
        "ubuntu_pro_attach_failed_at": None,
        "ubuntu_pro_attach_error": None,
    }
    assert auto.failure_fields(SimpleNamespace()) == {
        "ubuntu_pro_attach_failed_at": None,
        "ubuntu_pro_attach_error": None,
    }


def test_clear_failure_forgets_both():
    host = _host(failed_hours_ago=3, error="boom")
    auto.clear_failure(host)
    assert host.ubuntu_pro_attach_failed_at is None
    assert host.ubuntu_pro_attach_error is None


def test_an_accepted_answer_is_ignored_without_a_database():
    message = {"success": True, "result": {"accepted": True}}
    assert not auto.record_result(None, "host-1", message)
    assert not auto.record_result(None, None, {"success": False})


def test_attach_results_are_routed_to_the_recorder():
    routes = {
        types: (kind, loader)
        for types, kind, loader, _message in results._COMMAND_ROUTES  # pylint: disable=protected-access
    }
    kind, loader = routes[("ubuntu_pro_attach",)]
    assert kind == "recorder"
    assert callable(loader())
