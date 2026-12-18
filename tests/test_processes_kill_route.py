# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A kill request carries the process name the operator saw (ROADMAP 28.2,
2026-12-17).  The agent checks it against the live PID (PID reuse) and
refuses a kill without one, so the server requires it too: a request
without a name is a translated 400 and nothing is queued."""

# pylint: disable=missing-function-docstring

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.api import processes
from backend.services import agent_capability_service as capabilities


def _user():
    user = MagicMock()
    user.has_role.return_value = True
    user.id = "u1"
    user.userid = "admin@example.com"
    return user


def _kill(request):
    host = SimpleNamespace(fqdn="h1.example.com", is_agent_privileged=True)
    db = MagicMock()
    with patch.object(processes, "_get_active_host", return_value=host), patch.object(
        processes.queue_ops, "enqueue_message"
    ) as enqueue, patch.object(processes.db_module, "get_engine"), patch(
        "backend.services.audit_service.AuditService.log"
    ):
        try:
            result = processes.kill_host_process(
                "host-1", 4242, request, db=db, current_user=_user()
            )
        except HTTPException as error:
            return error, enqueue
    return result, enqueue


@pytest.mark.parametrize("name", [None, "", "   "])
def test_a_kill_without_the_process_name_is_refused(name):
    error, enqueue = _kill(processes.KillProcessRequest(expected_name=name))
    assert isinstance(error, HTTPException)
    assert error.status_code == 400
    assert "process name" in error.detail
    enqueue.assert_not_called()


def test_a_kill_with_no_body_is_refused():
    error, enqueue = _kill(processes.KillProcessRequest())
    assert isinstance(error, HTTPException) and error.status_code == 400
    enqueue.assert_not_called()


def test_the_name_rides_to_the_agent():
    result, enqueue = _kill(
        processes.KillProcessRequest(expected_name=" nginx ", force=True)
    )
    assert result.result is True
    command = enqueue.call_args.kwargs["message_data"]
    assert command["data"]["command_type"] == "kill_process"
    assert command["data"]["parameters"] == {
        "pid": 4242,
        "force": True,
        "expected_name": "nginx",
    }


def test_a_feature_the_host_turned_off_does_not_make_the_agent_limited():
    """config_management.enabled: false is the host owner's choice, not a
    gap in the agent (the agent reports ``turned_off_on_host``)."""
    report = {"unavailable": {"config_management": "turned_off_on_host"}}
    assert not capabilities.is_limited(report)
