# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The event loop never waits for a database connection (ROADMAP 28.20).

Production 2026-12-05: with the tenant pool in use, a heartbeat handled on the
event loop waited for a connection and stopped the loop for 63 s; requests
that were done could not give theirs back.  persistence/off_loop.py takes the
connection on a worker thread instead."""

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import QueuePool

from backend.api import agent
from backend.persistence import off_loop
from backend.websocket.messages import MessageType


@pytest.fixture(name="one_connection")
def _one_connection(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'p.db'}", poolclass=QueuePool,
        pool_size=1, max_overflow=0, pool_timeout=5,
    )  # fmt: skip
    yield engine
    engine.dispose()


def test_the_loop_keeps_running_while_the_pool_is_full(one_connection):
    held = one_connection.connect()  # the pool's only connection
    ticks = []

    async def ticker(stop):
        while not stop.is_set():
            ticks.append(1)
            await asyncio.sleep(0.02)

    async def scenario():
        stop = asyncio.Event()
        task = asyncio.create_task(ticker(stop))
        threading.Timer(0.5, held.close).start()  # a request finishing
        session = sessionmaker(bind=one_connection)()
        try:
            await off_loop.take_connection(session)
            assert session.get_bind() is one_connection
        finally:
            session.close()
        stop.set()
        await task

    asyncio.run(scenario())
    # About 25 ticks in the half second the pool was full; a blocked loop
    # would have managed one.
    assert len(ticks) >= 10


def test_a_tenant_heartbeat_takes_its_connection_before_it_is_handled(
    one_connection,
):
    order = []

    async def take(session):
        order.append(("take", session))

    async def handle(_message, _connection, session):
        order.append(("handle", session))

    message = SimpleNamespace(message_type=MessageType.HEARTBEAT)
    connection = SimpleNamespace(host_id="h1")
    with patch.object(off_loop, "take_connection", take), patch.object(
        agent, "_handle_message_by_type", handle
    ), patch(
        "backend.persistence.partitions.tenant_engine_for_host",
        return_value=one_connection,
    ):
        asyncio.run(agent._handle_time_sensitive_message(message, connection, None))
    assert [step for step, _s in order] == ["take", "handle"]
    assert order[0][1] is order[1][1]  # the same tenant session


def test_system_info_on_the_bootstrap_session_takes_its_own(one_connection):
    """SYSTEM_INFO picks its database itself (handle_system_info), so the
    dispatcher must not take a bootstrap connection it may never use."""
    taken = []

    async def take(session):
        taken.append(session)

    async def handle(*_args):
        return None

    message = SimpleNamespace(message_type=MessageType.SYSTEM_INFO)
    bootstrap = sessionmaker(bind=one_connection)()
    try:
        with patch.object(off_loop, "take_connection", take), patch.object(
            agent, "_handle_message_by_type", handle
        ):
            asyncio.run(
                agent._handle_time_sensitive_message(
                    message, SimpleNamespace(host_id="h1"), bootstrap
                )
            )
    finally:
        bootstrap.close()
    assert not taken
