# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""ROADMAP 28.5: the child-host and network-discovery paths of a compromised
agent (the parts the first two reviews left open).

Each test is a message from host A that, before this change, reached another
host's record or hurt the server, and must not.  The Pro+ handlers' own
checks are proven in the engine's tests
(sysmanage-professional-plus/module-source/child_host_handlers_engine/
test_child_host_identity.py and asset_discovery_engine's TestHostileReports);
these cover the OSS side: the shims in front of the engine, approval-time
linking, engine-path child results and discovery's name lookup.
"""

import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api import host_approval
from backend.api.handlers.child_host import control, listing
from backend.persistence import models
from backend.services import asset_discovery_service, child_host_result_handlers
from backend.websocket import inbound_identity, message_bounds
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_manager import server_queue_manager


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _host(db, fqdn, **kw):
    host = models.Host(
        fqdn=fqdn,
        active=True,
        status="up",
        approval_status="approved",
        host_token=f"token-{fqdn}-{uuid.uuid4().hex}",
        **kw,
    )
    db.add(host)
    db.commit()
    return host


def _child(db, parent, name, hostname=None, status="running"):
    child = models.HostChild(
        parent_host_id=parent.id,
        child_name=name,
        child_type="kvm",
        hostname=hostname,
        status=status,
        created_at=_now(),
        updated_at=_now(),
    )
    db.add(child)
    db.commit()
    return child


def _conn(host):
    return SimpleNamespace(host_id=host.id, hostname=host.fqdn)


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _fresh_log_limits():
    inbound_identity.reset_log_limits()
    yield
    inbound_identity.reset_log_limits()


@pytest.fixture
def engine_handler():
    """The Pro+ engine's handler, as the shims find it."""
    handler = AsyncMock(return_value={"message_type": "ok"})
    engine = SimpleNamespace(
        handle_child_host_delete_result=handler,
        handle_child_hosts_list_update=handler,
    )
    with patch.object(control.module_loader, "get_module", return_value=engine):
        yield handler


def _command(db, host, command_type="delete_child_host"):
    command_id = server_queue_manager.enqueue_message(
        message_type="command",
        message_data={"command_type": command_type},
        direction=QueueDirection.OUTBOUND,
        host_id=str(host.id),
        db=db,
    )
    db.commit()
    return command_id


# --- a bare delete_child_host result ------------------------------------------


def test_an_unrequested_delete_result_never_reaches_the_engine(
    db_session, engine_handler
):
    attacker = _host(db_session, "a.example")
    reply = _run(
        control.handle_child_host_delete_result(
            db_session,
            _conn(attacker),
            {"command_id": str(uuid.uuid4()), "result": {"child_name": "db1"}},
        )
    )
    assert reply["error_type"] == "command_not_found"
    engine_handler.assert_not_called()


def test_a_delete_result_for_another_hosts_command_is_refused(
    db_session, engine_handler
):
    attacker = _host(db_session, "a.example")
    victim = _host(db_session, "b.example")
    command_id = _command(db_session, victim)
    reply = _run(
        control.handle_child_host_delete_result(
            db_session, _conn(attacker), {"command_id": command_id}
        )
    )
    assert reply["error_type"] == "command_not_found"
    engine_handler.assert_not_called()


def test_a_delete_result_for_its_own_command_reaches_the_engine(
    db_session, engine_handler
):
    parent = _host(db_session, "hv.example")
    command_id = _command(db_session, parent)
    _run(
        control.handle_child_host_delete_result(
            db_session, _conn(parent), {"command_id": command_id}
        )
    )
    engine_handler.assert_awaited_once()


# --- size bounds on every path to the engine -----------------------------------


def test_child_host_messages_are_bounded_before_the_engine(db_session, engine_handler):
    parent = _host(db_session, "hv.example")
    message = {
        "child_hosts": [{"child_name": "x" * (message_bounds.MAX_STRING * 2)}]
        + [{}] * (message_bounds.item_limit(message_bounds.CHILD_HOST) + 5)
    }
    _run(listing.handle_child_hosts_list_update(db_session, _conn(parent), message))
    sent = engine_handler.await_args.args[2]
    assert len(sent["child_hosts"]) == message_bounds.item_limit(
        message_bounds.CHILD_HOST
    )
    assert len(sent["child_hosts"][0]["child_name"]) == message_bounds.MAX_STRING


def test_discovery_reports_are_bounded_above_the_engines_own_cut():
    # The engine keeps 4,096 sightings and says when it cut; the server's
    # bound must leave it something to cut.
    assert message_bounds.item_limit("network_discovery_report") > 4096


# --- approval-time linking ----------------------------------------------------


def test_approval_links_a_free_host_its_parent_named(db_session):
    # A name alone links nothing since 2026-12-20: the VM's MAC is the proof
    # (tests/test_child_link_proof_28_5.py has the refusals).
    parent = _host(db_session, "hv.example")
    child = _child(db_session, parent, "vm1", hostname="vm1.example")
    child.mac_addresses = '["52:54:00:00:00:01"]'
    vm = _host(db_session, "vm1.example")
    db_session.add(
        models.NetworkInterface(
            host_id=vm.id,
            interface_name="eth0",
            mac_address="52:54:00:00:00:01",
            last_updated=_now(),
        )
    )
    db_session.commit()
    host_approval._link_child_host(db_session, vm)  # pylint: disable=protected-access
    db_session.refresh(vm)
    db_session.refresh(child)
    assert vm.parent_host_id == parent.id and child.child_host_id == vm.id


def test_approval_never_makes_a_parent_its_own_child(db_session):
    parent = _host(db_session, "hv.example")
    _child(db_session, parent, "hv", hostname="hv.example")
    host_approval._link_child_host(
        db_session, parent
    )  # pylint: disable=protected-access
    db_session.refresh(parent)
    assert parent.parent_host_id is None


def test_approval_never_moves_another_parents_child(db_session):
    owner = _host(db_session, "hv1.example")
    attacker = _host(db_session, "hv2.example")
    vm = _host(db_session, "vm1.example", parent_host_id=owner.id)
    _child(db_session, attacker, "vm1", hostname="vm1.example")
    host_approval._link_child_host(db_session, vm)  # pylint: disable=protected-access
    db_session.refresh(vm)
    assert vm.parent_host_id == owner.id


def test_approval_links_nothing_when_two_parents_name_the_host(db_session):
    first = _host(db_session, "hv1.example")
    second = _host(db_session, "hv2.example")
    _child(db_session, first, "vm1", hostname="vm1.example")
    _child(db_session, second, "vm1", hostname="vm1.example")
    vm = _host(db_session, "vm1.example")
    host_approval._link_child_host(db_session, vm)  # pylint: disable=protected-access
    db_session.refresh(vm)
    assert vm.parent_host_id is None


def test_a_refused_child_name_match_does_not_rename_the_child(db_session):
    first = _host(db_session, "hv1.example")
    second = _host(db_session, "hv2.example")
    named = _child(db_session, first, "vm1")
    _child(db_session, second, "vm1")
    vm = _host(db_session, "vm1.example")
    host_approval._link_child_host(db_session, vm)  # pylint: disable=protected-access
    db_session.commit()
    db_session.refresh(named)
    assert named.hostname is None


# --- engine-path child results ------------------------------------------------


def test_an_engine_result_never_acts_on_another_parents_child(db_session):
    owner = _host(db_session, "hv1.example")
    attacker = _host(db_session, "hv2.example")
    vm = _host(db_session, "vm1.example", parent_host_id=owner.id)
    child = _child(db_session, owner, "vm1", hostname="vm1.example")
    child.child_host_id = vm.id
    db_session.commit()
    outcome = {"status": "succeeded", "error": None, "stderr": ""}

    def session_maker(_host_id):
        return lambda: _Borrowed(db_session)

    with patch("backend.persistence.partitions.host_sessionmaker", session_maker):
        child_host_result_handlers._apply_child_host_op_result(  # pylint: disable=protected-access
            f"delete:{child.id}", str(attacker.id), outcome
        )
    assert db_session.get(models.HostChild, child.id) is not None
    assert db_session.get(models.Host, vm.id) is not None


class _Borrowed:
    """The test's session as a context manager that does not close it."""

    def __init__(self, session):
        self.session = session

    def __enter__(self):
        return self.session

    def __exit__(self, *_exc):
        return False


# --- discovery's name lookup --------------------------------------------------


def test_a_reported_name_is_never_a_like_wildcard(db_session):
    _host(db_session, "printer.example")
    _host(db_session, "xay.example")
    named = asset_discovery_service._hosts_named(  # pylint: disable=protected-access
        db_session, ["%", "x_y"]
    )
    assert named == []


def test_a_reported_short_name_still_finds_its_host(db_session):
    host = _host(db_session, "printer.example")
    named = asset_discovery_service._hosts_named(  # pylint: disable=protected-access
        db_session, ["printer"]
    )
    assert named == [{"host_id": str(host.id), "fqdn": "printer.example"}]
