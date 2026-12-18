# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Commands a host refused by its own command policy (ROADMAP 28.3).

The agent answers a command its host does not accept with ``result.refused``
= ``command_policy``.  The server records that as its own kind of entry (not
a generic failure) and the host page lists it; these tests pin both, and
that the agent's untrusted fields are reduced to identifiers first.
"""

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.api import host_command_policy
from backend.api.message_handlers import handle_command_result
from backend.persistence.models import AuditLog, Host
from backend.services import command_policy_refusals as refusals


def _refused(command_type="install_packages", command_class="updates", **extra):
    return {
        "command_id": str(uuid.uuid4()),
        "command_type": command_type,
        "success": False,
        "result": {
            "refused": "command_policy",
            "command_class": command_class,
            "allowed_classes": ["inventory"],
            **extra,
        },
        "error": "Refused by this host's command policy: updates commands ...",
    }


def _host(session):
    host = Host(id=uuid.uuid4(), fqdn="policy.example.com", active=True)
    session.add(host)
    session.commit()
    return host


def _connection(host):
    return SimpleNamespace(host_id=host.id, hostname=host.fqdn)


def test_only_a_refusal_by_policy_is_one():
    assert refusals.policy_refusal(_refused()) == {
        "command_type": "install_packages",
        "command_class": "updates",
        "allowed_classes": ["inventory"],
    }
    plain_failure = {"success": False, "result": None, "error": "boom"}
    assert refusals.policy_refusal(plain_failure) is None
    signature_refusal = {"success": False, "result": {"refused": "bad_signature"}}
    assert refusals.policy_refusal(signature_refusal) is None
    succeeded = dict(_refused(), success=True)
    assert refusals.policy_refusal(succeeded) is None
    assert refusals.policy_refusal(None) is None


def test_the_agents_fields_are_reduced_to_identifiers():
    message = _refused(
        command_type="x'; DROP TABLE hosts; --",
        command_class="<script>",
    )
    message["result"]["allowed_classes"] = ["updates", "bogus", 7, "inventory"]
    got = refusals.policy_refusal(message)
    assert got == {
        "command_type": "unknown",
        "command_class": "unclassified",
        "allowed_classes": ["inventory", "updates"],
    }


def test_a_refused_result_is_recorded_on_the_host(session):
    host = _host(session)
    asyncio.run(handle_command_result(session, _connection(host), _refused()))
    session.commit()
    rows = (
        session.query(AuditLog).filter(AuditLog.entry_type == refusals.ENTRY_TYPE).all()
    )
    assert len(rows) == 1
    row = rows[0]
    assert row.entity_id == str(host.id)
    assert row.result == "FAILURE"
    assert row.details["refused"] == "command_policy"
    assert row.details["command_type"] == "install_packages"
    assert row.details["command_class"] == "updates"
    assert "install_packages" in row.description


def test_an_ordinary_failure_is_not_recorded_as_a_refusal(session):
    host = _host(session)
    message = {
        "command_id": str(uuid.uuid4()),
        "command_type": "install_packages",
        "success": False,
        "result": None,
        "error": "apt failed",
    }
    asyncio.run(handle_command_result(session, _connection(host), message))
    session.commit()
    assert (
        session.query(AuditLog)
        .filter(AuditLog.entry_type == refusals.ENTRY_TYPE)
        .count()
        == 0
    )


class _User:
    def __init__(self, admin=False, roles=()):
        self.is_admin = admin
        self._roles = set(roles)

    def has_role(self, role):
        return role in self._roles


def test_the_host_page_lists_the_refusals_newest_first(session):
    host = _host(session)
    connection = _connection(host)
    asyncio.run(handle_command_result(session, connection, _refused()))
    asyncio.run(
        handle_command_result(
            session, connection, _refused("execute_script", "scripts")
        )
    )
    session.commit()
    got = host_command_policy.host_refused_commands(
        str(host.id), db=session, current_user=_User(admin=True)
    )
    assert got["window_days"] == refusals.WINDOW_DAYS
    assert {r["command_type"] for r in got["refusals"]} == {
        "install_packages",
        "execute_script",
    }
    assert {r["command_class"] for r in got["refusals"]} == {"updates", "scripts"}
    stamps = [r["timestamp"] for r in got["refusals"]]
    assert stamps == sorted(stamps, reverse=True)
    assert got["refusals"][0]["allowed_classes"] == ["inventory"]


def test_another_hosts_refusals_are_not_listed(session):
    host = _host(session)
    other = Host(id=uuid.uuid4(), fqdn="other.example.com", active=True)
    session.add(other)
    session.commit()
    asyncio.run(handle_command_result(session, _connection(other), _refused()))
    session.commit()
    got = host_command_policy.host_refused_commands(
        str(host.id), db=session, current_user=_User(admin=True)
    )
    assert got["refusals"] == []


def test_the_list_needs_view_host_details(session):
    from backend.security.roles import SecurityRoles

    host = _host(session)
    with pytest.raises(HTTPException) as denied:
        host_command_policy.host_refused_commands(
            str(host.id), db=session, current_user=_User()
        )
    assert denied.value.status_code == 403
    allowed = _User(roles=[SecurityRoles.VIEW_HOST_DETAILS])
    assert (
        host_command_policy.host_refused_commands(
            str(host.id), db=session, current_user=allowed
        )["refusals"]
        == []
    )


def test_a_bad_or_unknown_host_is_refused(session):
    admin = _User(admin=True)
    with pytest.raises(HTTPException) as bad:
        host_command_policy.host_refused_commands(
            "nope", db=session, current_user=admin
        )
    assert bad.value.status_code == 400
    with pytest.raises(HTTPException) as missing:
        host_command_policy.host_refused_commands(
            str(uuid.uuid4()), db=session, current_user=admin
        )
    assert missing.value.status_code == 404


def test_the_route_is_registered_under_api_v1():
    from backend.main import app

    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/api/v1/host/{host_id}/refused-commands" in paths
