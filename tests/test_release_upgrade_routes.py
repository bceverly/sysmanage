# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The release-upgrade routes, the result handler, and the two older entry
points that now use the agent's method (ROADMAP 28.16, G24 / E20)."""

# pylint: disable=missing-function-docstring,redefined-outer-name

import asyncio
import contextlib
import json
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.api import lifecycle_actions
from backend.api import message_handlers
from backend.api.updates import os_upgrade_routes as osr
from backend.api.updates import release_upgrade_routes as routes
from backend.persistence import models
from backend.security.roles import SecurityRoles
from backend.services import agent_capability_service as caps

MOD = "backend.api.updates.release_upgrade_routes"


def _report(section):
    return json.dumps(
        caps.normalize_report(
            {"schema_version": 1, "commands": ["os_release_upgrade"],
             "release_upgrade": section}
        )
    )  # fmt: skip


def _host(db_session, section=None, release="Alpine 3.21.2"):
    host = models.Host(
        id=uuid.uuid4(),
        fqdn="alp.example",
        active=True,
        approval_status="approved",
        platform="Linux",
        platform_release=release,
        agent_capabilities=_report(section) if section else None,
    )
    db_session.add(host)
    db_session.commit()
    return host


def _user(*roles):
    granted = set(roles)
    return SimpleNamespace(id=None, has_role=lambda role: role in granted)


@contextlib.contextmanager
def _bound(db_session, user=None):
    with (
        patch(f"{MOD}.request_sessionmaker", return_value=lambda: _Ctx(db_session)),
        patch(f"{MOD}.load_user_on_main",
              return_value=user or _user(SecurityRoles.APPLY_HOST_OS_UPGRADE)),
        patch(f"{MOD}.AuditService.log") as audit,
        patch("backend.websocket.queue_operations.QueueOperations.enqueue_message")
        as enqueue,
    ):  # fmt: skip
        yield audit, enqueue


class _Ctx:
    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, *_exc):
        return False


ALPINE = {"method": "apk-branch", "supported": True, "current": "3.21.2"}


def test_hosts_lists_eligibility(db_session):
    _host(db_session, ALPINE)
    with _bound(db_session):
        rows = routes.release_upgrade_hosts()["hosts"]
    assert rows[0]["method"] == "apk-branch" and rows[0]["eligible"]
    assert rows[0]["needs_target"] is True and rows[0]["job"] is None


def test_start_needs_a_target_for_alpine(db_session):
    host = _host(db_session, ALPINE)
    with _bound(db_session), pytest.raises(HTTPException) as refused:
        routes.start_release_upgrade(
            str(host.id), routes.ReleaseUpgradeStart(), current_user="a@example.com"
        )
    assert refused.value.status_code == 409


def test_start_queues_and_audits(db_session):
    host = _host(db_session, ALPINE)
    with _bound(db_session) as (audit, enqueue):
        out = routes.start_release_upgrade(
            str(host.id),
            routes.ReleaseUpgradeStart(to_version="3.22"),
            current_user="a@example.com",
        )
    assert out["job"]["to_version"] == "3.22" and out["job"]["method"] == "apk-branch"
    enqueue.assert_called_once()
    audit.assert_called_once()
    assert db_session.query(models.ReleaseUpgradeJob).count() == 1


def test_start_requires_the_role(db_session):
    host = _host(db_session, ALPINE)
    with _bound(db_session, _user()), pytest.raises(HTTPException) as refused:
        routes.start_release_upgrade(
            str(host.id), routes.ReleaseUpgradeStart(), current_user="a@example.com"
        )
    assert refused.value.status_code == 403


def test_start_unknown_host_is_404(db_session):
    with _bound(db_session), pytest.raises(HTTPException) as refused:
        routes.start_release_upgrade(
            str(uuid.uuid4()), routes.ReleaseUpgradeStart(), current_user="a@x.com"
        )
    assert refused.value.status_code == 404


def test_result_is_routed_to_the_job(db_session):
    host = _host(db_session, ALPINE)
    job = models.ReleaseUpgradeJob(host_id=host.id, method="apk-branch",
                                   status="pending")  # fmt: skip
    db_session.add(job)
    db_session.commit()
    connection = SimpleNamespace(host_id=host.id, hostname="alp")
    message = {
        "command_type": "os_release_upgrade",
        "success": False,
        "error": "ERROR: unable to select packages",
        "result": {"job_id": str(job.id), "method": "apk-branch"},
    }
    with patch.object(message_handlers, "_close_out_command"):
        asyncio.run(
            message_handlers.handle_command_result(db_session, connection, message)
        )
    db_session.refresh(job)
    assert job.status == "failed" and "unable to select" in job.error_message


def test_execute_os_upgrades_uses_the_agent_method(db_session):
    host = _host(db_session, {"method": "freebsd-update", "supported": True},
                 release="14.2-RELEASE")  # fmt: skip
    host.platform = "FreeBSD"
    upgrade = SimpleNamespace(available_version="14.3-RELEASE")
    queue = MagicMock()
    with patch("backend.websocket.queue_operations.QueueOperations",
               return_value=queue):  # fmt: skip
        out = osr._start_with_agent_method(db_session, host, [upgrade], None)
    assert out["status"] == "success" and out["job"]["to_version"] == "14.3-RELEASE"
    assert out["job"]["method"] == "freebsd-update"
    older = SimpleNamespace(agent_capabilities=None)
    assert osr._start_with_agent_method(db_session, older, [upgrade], None) is None


def test_execute_os_upgrades_reports_a_refusal(db_session):
    host = _host(db_session, {"method": "macos-startosinstall", "supported": False,
                              "reason": "needs_volume_owner"})  # fmt: skip
    out = osr._start_with_agent_method(
        db_session, host, [SimpleNamespace(available_version="26.1")], None
    )
    assert out["status"] == "error" and "needs_volume_owner" in out["message"]


def test_lifecycle_job_takes_the_agent_method(db_session):
    host = _host(db_session, {"method": "leapp", "supported": True},
                 release="Rocky 9.5")  # fmt: skip
    assert lifecycle_actions._agent_method(host) == "leapp"
    older = _host(db_session, None, release="Rocky 9.5")
    assert lifecycle_actions._agent_method(older) is None
