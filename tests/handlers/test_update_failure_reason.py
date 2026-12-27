# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A failed update's reason reaches the console (netbsd, 2026-12-26: restate
5.5.0.2 -> 6.0.0.7 never applied and only the agent's log said why).

The agent's reason is kept on the package's execution log, a request or no
request, and the update lists carry ``last_failure`` even after the agent's
rescan has replaced the package's row."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy.orm import sessionmaker

from backend.api.update_handlers import handle_update_apply_result
from backend.api.updates import execution_routes, query_routes
from backend.persistence import models
from backend.services import update_failures

REASON = (
    "install_failed: The root helper refused this because its rules file "
    '/usr/pkg/etc/sysmanage-agent-helper.json has no "package_installs" section'
)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _listed(session, host, status="available"):
    row = models.PackageUpdate(
        host_id=host.id,
        package_name="restate",
        current_version="5.5.0.2",
        available_version="6.0.0.7",
        package_manager="restate-release",
        update_type="enhancement",
        status=status,
        discovered_at=_now(),
        created_at=_now(),
        updated_at=_now(),
    )
    session.add(row)
    return row


def _host(session, pending=True):
    host = models.Host(
        fqdn="netbsd.example", ipv4="192.168.4.51", active=True, status="up",
        approval_status="approved",
    )  # fmt: skip
    session.add(host)
    session.flush()
    _listed(session, host, "updating")
    if pending:
        session.add(
            models.UpdateExecutionLog(
                host_id=host.id, package_name="restate",
                package_manager="restate-release", from_version="5.5.0.2",
                to_version="6.0.0.7", execution_status="pending",
                created_at=_now() - timedelta(minutes=1),
                updated_at=_now() - timedelta(minutes=1),
            )
        )  # fmt: skip
    session.commit()
    return host


async def _fail(session, connection, host):
    connection.host_id = host.id
    message = {
        "hostname": "netbsd.example",
        "updated_packages": [],
        "failed_packages": [
            {"package_name": "restate", "package_manager": "restate-release",
             "error": REASON}
        ],
    }  # fmt: skip
    with patch("backend.utils.host_validation.validate_host_id", return_value=True):
        answer = await handle_update_apply_result(session, connection, message)
    assert answer["message_type"] == "success"


def _rescan(session, host):
    """As the agent's rescan does: every row of the host replaced."""
    session.query(models.PackageUpdate).filter_by(host_id=host.id).delete()
    _listed(session, host)
    session.commit()


def _factory(session):
    return sessionmaker(bind=session.get_bind())


@pytest.mark.parametrize("pending", [True, False])
@pytest.mark.asyncio
async def test_the_reason_survives_the_rescan(session, mock_connection, pending):
    host = _host(session, pending)
    await _fail(session, mock_connection, host)
    _rescan(session, host)
    with patch.object(query_routes, "request_sessionmaker", lambda: _factory(session)):
        one = query_routes.get_host_updates(
            host.id, package_manager=None, security_only=None, system_only=None,
            application_only=None, dependencies=None,
        )  # fmt: skip
        every = query_routes.get_all_updates(
            security_only=None, system_only=None, application_only=None,
            package_manager=None, limit=100, offset=0, dependencies=None,
        )  # fmt: skip
    for rows in (one["updates"], every["updates"]):
        (row,) = [r for r in rows if r["package_name"] == "restate"]
        assert row["last_failure"]["error"] == REASON
        assert row["last_failure"]["to_version"] == "6.0.0.7"
    logs = session.query(models.UpdateExecutionLog).filter_by(host_id=host.id).all()
    assert len(logs) == 1 and logs[0].execution_status == "failed"


@pytest.mark.asyncio
async def test_a_new_request_or_a_success_clears_it(session, mock_connection):
    host = _host(session)
    await _fail(session, mock_connection, host)
    session.add(
        models.UpdateExecutionLog(
            host_id=host.id, package_name="restate", package_manager="restate-release",
            from_version="5.5.0.2", to_version="6.0.0.7", execution_status="pending",
            created_at=_now() + timedelta(minutes=1),
            updated_at=_now() + timedelta(minutes=1),
        )
    )  # fmt: skip
    session.commit()
    keys = [(str(host.id), "restate", "restate-release")]
    assert update_failures.last_failures(session, keys) == {}


def test_no_keys_no_query(session):
    assert update_failures.last_failures(session, []) == {}
    assert update_failures.last_failures(session, [(None, "a", "b")]) == {}


def test_a_long_reason_is_bounded():
    assert len(update_failures.reason_of({"error": "x" * 10000})) == 4000
    assert update_failures.reason_of({"reason": "refused_disk_space"}) == (
        "refused_disk_space"
    )


def test_without_a_name_nothing_is_recorded(session):
    assert update_failures.record_without_request(session, None, {}) is None


@pytest.mark.asyncio
async def test_the_execution_log_answers(session, mock_connection):
    """It read columns the model does not have: every host with a log got 500."""
    host = _host(session)
    await _fail(session, mock_connection, host)
    with patch.object(
        execution_routes, "request_sessionmaker", lambda: _factory(session)
    ):
        answer = execution_routes.get_execution_log(
            host.id, limit=50, offset=0, dependencies=None
        )
    logs = answer["execution_logs"]
    assert len(logs) == 1
    log = logs[0]
    assert log["status"] == "failed" and log["success"] is False
    assert log["error_message"] == REASON
