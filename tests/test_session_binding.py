# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A host with an agent key on record is served only to a session whose
connection token was issued to that host (security/session_binding.py).

Before this, a stolen host token plus any anonymous connection token -- which
/agent/auth hands to anyone, for first registration -- was enough to speak or
poll as the host, which is what the agent's ML-DSA key was meant to stop.
"""

import asyncio
import base64
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api import agent_poll
from backend.persistence import models
from backend.persistence.db import Base, get_db
from backend.security import session_binding
from backend.security.communication_security import websocket_security
from backend.websocket import poll_presence

ENROLLED = str(uuid.uuid4())  # has an agent key on record
KEYLESS = str(uuid.uuid4())  # an older agent, no key yet


def _token(host_id=None):
    return websocket_security.generate_connection_token("h", "testclient", host_id)


def _host(host_id, key):
    return SimpleNamespace(id=uuid.UUID(host_id), agent_pq_key=key)


def _connection(token_host_id=None):
    return SimpleNamespace(
        binding_enforced=True,
        token_host_id=token_host_id,
        websocket=SimpleNamespace(close=AsyncMock()),
    )


# --- the token ---------------------------------------------------------------


def test_the_token_names_the_proven_host_and_its_signature_covers_it():
    token = _token(ENROLLED)
    assert websocket_security.validate_connection_token(token, "testclient")[0]
    assert websocket_security.token_host_id(token) == ENROLLED

    data = json.loads(base64.b64decode(token))
    data["payload"]["host_id"] = KEYLESS  # re-pointed at another host
    forged = base64.b64encode(json.dumps(data).encode()).decode()
    assert not websocket_security.validate_connection_token(forged, "testclient")[0]


def test_a_token_from_a_request_that_proved_no_host_names_none():
    assert websocket_security.token_host_id(_token()) is None
    assert websocket_security.token_host_id("not base64 json") is None
    assert websocket_security.token_host_id(None) is None


# --- the rule ----------------------------------------------------------------


def test_bound():
    assert session_binding.bound(_host(KEYLESS, None), None)  # no key: as before
    assert session_binding.bound(None, None)
    enrolled = _host(ENROLLED, "key")
    assert session_binding.bound(enrolled, ENROLLED)
    assert not session_binding.bound(enrolled, None)
    assert not session_binding.bound(enrolled, KEYLESS)


def test_claimed_host_id():
    assert session_binding.claimed_host_id({"data": {"host_id": ENROLLED}}) == ENROLLED
    assert session_binding.claimed_host_id({"host_id": ENROLLED}) == ENROLLED
    assert session_binding.claimed_host_id({"data": {"host_id": "nope"}}) is None
    assert session_binding.claimed_host_id("text") is None


# --- the WebSocket -----------------------------------------------------------


def _refuse(message, connection, enrolled):
    with patch.object(
        session_binding, "key_enrolled", side_effect=lambda h: h in enrolled
    ) as lookup:
        refused = asyncio.run(session_binding.refuse_unbound(message, connection))
    return refused, lookup


def test_a_message_as_an_enrolled_host_on_someone_elses_token_closes_the_socket():
    connection = _connection(token_host_id=None)
    refused, _ = _refuse({"data": {"host_id": ENROLLED}}, connection, {ENROLLED})
    assert refused
    connection.websocket.close.assert_awaited_once()
    assert connection.websocket.close.await_args.kwargs["code"] == 4001


def test_a_message_as_the_tokens_own_host_needs_no_lookup():
    connection = _connection(token_host_id=ENROLLED)
    refused, lookup = _refuse({"data": {"host_id": ENROLLED}}, connection, {ENROLLED})
    assert not refused
    lookup.assert_not_called()


def test_a_keyless_host_is_unaffected_and_looked_up_once():
    connection = _connection()
    for _ in range(3):
        refused, lookup = _refuse({"data": {"host_id": KEYLESS}}, connection, set())
        assert not refused
    assert lookup.call_count == 0  # the first call's answer was remembered
    assert KEYLESS in connection.keyless_hosts
    connection.websocket.close.assert_not_awaited()


def test_only_websocket_sessions_are_checked_here():
    connection = _connection()
    connection.binding_enforced = None  # a poll's stand-in connection
    refused, lookup = _refuse({"data": {"host_id": ENROLLED}}, connection, {ENROLLED})
    assert not refused
    lookup.assert_not_called()


def test_system_info_proving_an_enrolled_host_on_another_token_is_refused():
    enrolled = _host(ENROLLED, "key")
    connection = _connection(token_host_id=None)
    assert asyncio.run(session_binding.system_info_refused(connection, enrolled))
    connection.websocket.close.assert_awaited_once()

    for allowed in (_connection(ENROLLED), SimpleNamespace(binding_enforced=None)):
        assert not asyncio.run(session_binding.system_info_refused(allowed, enrolled))
    keyless = _host(KEYLESS, None)
    assert not asyncio.run(session_binding.system_info_refused(_connection(), keyless))


# --- the poll (and the secret routes, which share _verify_host) ---------------


@pytest.fixture(name="client")
def _client():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine)
    session = make()
    for host_id, key in ((ENROLLED, "key"), (KEYLESS, None)):
        session.add(
            models.Host(
                id=uuid.UUID(host_id), fqdn=f"{host_id}.example", active=True,
                status="up", approval_status="approved", host_token=host_id,
                agent_pq_key=key,
            )
        )  # fmt: skip
    session.commit()
    session.close()

    app = FastAPI()
    app.include_router(agent_poll.router, prefix="/api")

    def _db():
        db = make()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _db
    with patch.object(agent_poll, "tenant_engine_for_host", return_value=None):
        yield TestClient(app)
    for host_id in (ENROLLED, KEYLESS):
        poll_presence.forget(host_id)
    engine.dispose()


def _poll(client, host_id, token):
    return client.post(
        "/api/agent/poll",
        json={"host_id": host_id},
        headers={"Authorization": f"Bearer {token}", "X-Host-Token": host_id},
    )


def test_an_enrolled_host_polls_only_with_a_token_issued_to_it(client):
    assert _poll(client, ENROLLED, _token()).status_code == 401
    assert _poll(client, ENROLLED, _token(KEYLESS)).status_code == 401
    assert _poll(client, ENROLLED, _token(ENROLLED)).status_code == 200


def test_a_keyless_host_polls_as_before(client):
    assert _poll(client, KEYLESS, _token()).status_code == 200
