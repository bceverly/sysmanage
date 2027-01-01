# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Sealed HTTP polling (backend/api/agent_poll_sealed.py, security/poll_keys.py).

A sealed poll must be served exactly like a plain one, keep its tokens out of
sight, and refuse whatever a middleman alters.  With "refuse agents without
the channel" on, a plain poll must be refused -- otherwise refusing the
WebSocket upgrade would be the way round the channel.
"""

# pylint: disable=redefined-outer-name,protected-access

import asyncio
import json
import os
import time
import uuid
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api import agent_poll, agent_poll_sealed
from backend.persistence import models
from backend.persistence.db import Base, get_db
from backend.security import poll_keys, pq_channel, pq_poll
from backend.websocket import poll_presence

if not pq_channel.supported():
    pytest.skip("no ML-KEM / ML-DSA here", allow_module_level=True)

HOST = str(uuid.uuid4())
SECRET = "host-secret-of-HOST"
SIGNING = pq_channel.modules()[1].MLDSA87PrivateKey.generate()
PIN = pq_channel.key_sha256(SIGNING.public_key().public_bytes_raw())


@pytest.fixture
def client(tmp_path):
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine)
    with make() as session:
        session.add(
            models.Host(
                id=uuid.UUID(HOST), fqdn="a.example", active=True, status="up",
                approval_status="approved", host_token=SECRET,
            )
        )  # fmt: skip
        session.commit()

    def _db():
        session = make()
        try:
            yield session
        finally:
            session.close()

    app = FastAPI()
    app.include_router(agent_poll.router, prefix="/api")
    app.include_router(agent_poll_sealed.router, prefix="/api")
    app.dependency_overrides[get_db] = _db
    with patch.object(
        poll_keys, "key_path", lambda: tmp_path / poll_keys.KEY_FILE
    ), patch.object(
        agent_poll_sealed.pq_link, "signing_key", lambda: SIGNING
    ), patch.object(
        agent_poll, "tenant_engine_for_host", return_value=None
    ), patch.object(
        agent_poll.websocket_security,
        "validate_connection_token",
        return_value=(True, "conn-1", ""),
    ), patch.object(
        agent_poll.server_queue_manager, "dequeue_messages_for_host", return_value=[]
    ):
        poll_keys._cache.update({"mtime": None, "keys": {}})
        yield TestClient(app)
    poll_presence.forget(HOST)
    engine.dispose()


def _published(client):
    response = client.get("/api/agent/pq-poll-key")
    assert response.status_code == 200
    return pq_poll.verify_publication(response.json(), PIN)


def _sealed(client, host_token=SECRET, published=None):
    inner = {
        "authorization": "Bearer good-token",
        "host_token": host_token,
        "poll": {"host_id": HOST, "messages": []},
    }
    return pq_poll.SealedPoll(published or _published(client), json.dumps(inner))


def test_the_published_key_is_signed_by_the_identity_key(client):
    assert _published(client).server_key_sha256 == PIN


def test_the_key_is_stored_privately_and_reused(client, tmp_path):
    first = _published(client).kid
    assert _published(client).kid == first
    path = tmp_path / poll_keys.KEY_FILE
    assert path.exists()
    if os.name != "nt":  # Windows has no POSIX file modes
        assert path.stat().st_mode & 0o777 == 0o600


def test_a_sealed_poll_is_served_and_answered_sealed(client):
    poll = _sealed(client)
    response = client.post("/api/agent/poll-sealed", json=poll.envelope)
    assert response.status_code == 200
    assert "messages" not in response.json()  # sealed, not plain
    answer = json.loads(poll.open_reply(response.json()))
    assert answer["messages"] == [] and answer["poll_interval"] == 5
    assert poll_presence.recently_polled(HOST)


def test_the_tokens_never_travel_in_the_clear(client):
    poll = _sealed(client)
    assert SECRET not in json.dumps(poll.envelope)
    assert "good-token" not in json.dumps(poll.envelope)


def test_the_hosts_own_secret_is_still_required(client):
    response = client.post(
        "/api/agent/poll-sealed", json=_sealed(client, host_token="wrong").envelope
    )
    assert response.status_code == 401


def test_an_altered_poll_is_rejected(client):
    envelope = _sealed(client).envelope
    envelope["data"] = envelope["data"][:-4] + (
        "AAAA" if envelope["data"][-4:] != "AAAA" else "BBBB"
    )
    response = client.post("/api/agent/poll-sealed", json=envelope)
    assert response.status_code == 400
    assert response.json()["detail"]["code"] == "pq_poll_rejected"


def test_an_unknown_key_asks_for_a_refetch(client):
    published = _published(client)
    published.kid = "0" * 32
    response = client.post(
        "/api/agent/poll-sealed", json=_sealed(client, published=published).envelope
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "pq_poll_key_stale"


def test_a_replay_outside_the_window_is_rejected(client):
    envelope = _sealed(client).envelope
    later = time.time() + pq_poll.MAX_SKEW_SECONDS + 5
    with patch.object(pq_poll.time, "time", return_value=later):
        response = client.post("/api/agent/poll-sealed", json=envelope)
    assert response.status_code == 400


def test_keys_rotate_before_expiry_and_old_ones_still_open(client):
    old = _published(client)
    poll = _sealed(client, published=old)
    near_end = old.not_after - poll_keys.ROTATE_BEFORE_SECONDS + 1
    with patch.object(poll_keys.time, "time", return_value=near_end):
        newer = poll_keys.current()
    assert newer.kid != old.kid
    assert set(poll_keys.keys()) == {old.kid, newer.kid}
    response = client.post("/api/agent/poll-sealed", json=poll.envelope)
    assert response.status_code == 200


def test_expired_keys_are_deleted_at_rotation(client, tmp_path):
    old = _published(client)
    with patch.object(poll_keys.time, "time", return_value=old.not_after + 1):
        poll_keys.current()
    stored = json.loads((tmp_path / poll_keys.KEY_FILE).read_text())["keys"]
    assert len(stored) == 1
    assert pq_poll.PollKey.from_record(stored[0]).kid != old.kid


def test_a_server_without_ml_dsa_says_so(client):
    with patch.object(agent_poll_sealed.pq_link, "signing_key", lambda: None):
        assert client.get("/api/agent/pq-poll-key").status_code == 404
        assert client.post("/api/agent/poll-sealed", json={}).status_code == 404


def test_plain_polls_are_refused_once_the_channel_is_required(client):
    with patch.object(agent_poll.pq_link, "required", return_value=True):
        plain = client.post(
            "/api/agent/poll",
            json={"host_id": HOST},
            headers={"Authorization": "Bearer good-token", "X-Host-Token": SECRET},
        )
        sealed = client.post("/api/agent/poll-sealed", json=_sealed(client).envelope)
    assert plain.status_code == 426
    assert plain.json()["detail"]["code"] == "pq_channel_required"
    assert sealed.status_code == 200


# ---------------------------------------------------------- sealed REST calls


def _sealed_call(client, path, body, host_token=SECRET):
    inner = {
        "path": path,
        "authorization": "Bearer good-token",
        "host_token": host_token,
        "body": body,
    }
    return pq_poll.SealedPoll(_published(client), json.dumps(inner))


def test_a_sealed_call_reaches_its_handler_and_is_answered_sealed(client):
    seen = {}

    def fake_handler(**kwargs):
        seen.update(kwargs, sealed=agent_poll.SEALED_CALL.get())
        agent_poll.refuse_plain_if_required()  # must pass inside the seal
        return agent_poll_sealed.JSONResponse({"keys": ["SECRET-KEY"]})

    route = (
        "/api/agent/backup-key",
        agent_poll_sealed._credentialed(
            fake_handler, agent_poll_sealed.agent_backup_key.KeyRequest
        ),
    )
    call = _sealed_call(client, route[0], {"host_id": HOST, "run_id": "r1"})
    with patch.dict(agent_poll_sealed.SEALED_ROUTES, dict([route])), patch.object(
        agent_poll.pq_link, "required", return_value=True
    ):
        response = client.post("/api/agent/sealed", json=call.envelope)
    assert response.status_code == 200
    assert "SECRET-KEY" not in response.text
    assert json.loads(call.open_reply(response.json())) == {
        "status": 200,
        "body": {"keys": ["SECRET-KEY"]},
    }
    assert seen["sealed"] is True
    assert seen["authorization"] == "Bearer good-token"
    assert seen["x_host_token"] == SECRET
    assert agent_poll.SEALED_CALL.get() is False  # reset afterwards


def test_a_handlers_refusal_comes_back_sealed(client):
    def refusing(**_):
        raise agent_poll_sealed.HTTPException(status_code=403, detail="not yours")

    route = {
        "/api/agent/backup-key": agent_poll_sealed._credentialed(
            refusing, agent_poll_sealed.agent_backup_key.KeyRequest
        )
    }
    call = _sealed_call(
        client, "/api/agent/backup-key", {"host_id": HOST, "run_id": "r"}
    )
    with patch.dict(agent_poll_sealed.SEALED_ROUTES, route):
        response = client.post("/api/agent/sealed", json=call.envelope)
    assert response.status_code == 200
    assert json.loads(call.open_reply(response.json())) == {
        "status": 403,
        "body": {"detail": "not yours"},
    }


@pytest.mark.parametrize("path", ["/api/agent/poll", "/api/admin/anything", None])
def test_only_listed_handlers_can_be_reached(client, path):
    call = _sealed_call(client, path, {})
    response = client.post("/api/agent/sealed", json=call.envelope)
    assert response.status_code == 422


def test_the_secret_endpoints_refuse_plain_calls_once_required():
    from backend.api import (  # noqa: PLC0415
        agent_backup_key,
        agent_cloud_backup,
        agent_offsite,
    )

    calls = [
        (agent_backup_key.agent_backup_key, agent_backup_key.KeyRequest),
        (
            agent_cloud_backup.agent_cloud_backup_secret,
            agent_cloud_backup.SecretRequest,
        ),
        (agent_cloud_backup.agent_cloud_backup_code, agent_cloud_backup.RunRequest),
        (agent_offsite.agent_offsite_cloud_secret, agent_cloud_backup.RunRequest),
        (
            agent_poll_sealed.agent_package_vouch.agent_package_hashes,
            agent_poll_sealed.agent_package_vouch.HashRequest,
        ),
    ]
    assert set(agent_poll_sealed.SEALED_ROUTES) == {
        "/api/agent/auth",
        "/api/host/register",
        "/api/agent/backup-key",
        "/api/agent/cloud-backup-secret",
        "/api/agent/cloud-backup-code",
        "/api/agent/offsite-cloud-secret",
        "/api/agent/package-hashes",
        "/api/agent/helper-rebind",
    }
    with patch.object(agent_poll.pq_link, "required", return_value=True):
        for handler, _model in calls:
            with pytest.raises(agent_poll_sealed.HTTPException) as refused:
                handler(request=None, payload=None, authorization=None,
                        x_host_token=None, db=None)  # fmt: skip
            assert refused.value.status_code == 426


def test_registration_refuses_plain_calls_once_required_but_auth_serves_the_lane():
    """A plain /agent/auth still gets a token (the upgrade lane needs one) but
    never enrolls a post-quantum key: a middleman could offer its own."""
    with patch.object(agent_poll.pq_link, "required", return_value=True), patch.object(
        agent_poll_sealed.agent.agent_pq_auth, "issue", return_value={"ok": 1}
    ) as issue:
        request = MagicMock()
        assert asyncio.run(agent_poll_sealed.agent.authenticate_agent(request)) == {
            "ok": 1
        }
        assert issue.call_args.kwargs == {"enroll": False}
        with pytest.raises(agent_poll_sealed.HTTPException) as refused:
            agent_poll_sealed.host.register_host(
                agent_poll_sealed.host.HostRegistration.model_construct()
            )
        assert refused.value.status_code == 426


# ------------------------------------------- registration and connection token


def _opened(call, response):
    assert response.status_code == 200
    return json.loads(call.open_reply(response.json()))


def test_a_sealed_auth_reads_its_headers_from_inside_the_seal(client):
    auth = agent_poll_sealed.agent
    inner = {
        "path": "/api/agent/auth",
        "headers": {
            "x-agent-hostname": "a.example",
            "x-host-id": HOST,
            "x-host-token": SECRET,
        },
        "body": {},
    }
    call = pq_poll.SealedPoll(_published(client), json.dumps(inner))
    with patch.object(
        auth, "verified_host_id", return_value=HOST
    ) as verified, patch.object(auth, "websocket_security") as security, patch.object(
        agent_poll.pq_link, "required", return_value=True
    ):
        security.is_connection_rate_limited.return_value = False
        security.generate_connection_token.return_value = "CONNECTION-TOKEN"
        response = client.post("/api/agent/sealed", json=call.envelope)
    assert "CONNECTION-TOKEN" not in response.text
    opened = _opened(call, response)
    assert opened["status"] == 200
    assert opened["body"]["connection_token"] == "CONNECTION-TOKEN"
    # This server takes the token inside the channel, not in the URL.
    assert opened["body"]["pq_channel_token"] == 1
    verified.assert_called_once_with(HOST, SECRET)
    security.record_connection_attempt.assert_called_once_with(f"host:{HOST}")
    assert security.generate_connection_token.call_args[0][0] == "a.example"


def test_a_sealed_auth_rate_limit_keeps_its_wait(client):
    auth = agent_poll_sealed.agent
    inner = {"path": "/api/agent/auth", "headers": {}, "body": {}}
    call = pq_poll.SealedPoll(_published(client), json.dumps(inner))
    with patch.object(auth, "websocket_security") as security:
        security.is_connection_rate_limited.return_value = True
        security.retry_after.return_value = 42
        opened = _opened(call, client.post("/api/agent/sealed", json=call.envelope))
    assert opened["status"] == 429
    assert opened["body"]["retry_after"] == 42


def test_a_sealed_registration_returns_the_host_token_sealed(client):
    seen = {}

    def register(data, client_cert=None, request=None):
        seen["data"] = data
        seen["cert"] = client_cert  # forwarded by nginx; none in this test
        seen["request"] = request  # the failed-credential limit keys on it (28.4)
        seen["sealed"] = agent_poll.SEALED_CALL.get()
        return {"id": uuid.UUID(HOST), "host_token": "NEW-HOST-TOKEN"}

    body = {"hostname": "new.example", "fqdn": "new.example", "active": True}
    call = pq_poll.SealedPoll(
        _published(client),
        json.dumps({"path": "/api/host/register", "body": body}),
    )
    with patch.object(agent_poll_sealed.host, "register_host", register):
        response = client.post("/api/agent/sealed", json=call.envelope)
    assert "NEW-HOST-TOKEN" not in response.text
    opened = _opened(call, response)
    assert opened == {
        "status": 200,
        "body": {"id": HOST, "host_token": "NEW-HOST-TOKEN"},
    }
    assert seen["data"].fqdn == "new.example"
    assert seen["cert"] is None
    assert seen["request"] is not None
    assert seen["sealed"] is True


def test_a_sealed_body_that_fails_its_model_answers_422_sealed(client):
    call = pq_poll.SealedPoll(
        _published(client),
        json.dumps({"path": "/api/host/register", "body": {"fqdn": "x"}}),
    )
    opened = _opened(call, client.post("/api/agent/sealed", json=call.envelope))
    assert opened["status"] == 422
    assert any("hostname" in item["loc"] for item in opened["body"]["detail"])


def test_the_poll_key_says_what_this_server_seals(client):
    """Signed into the document, so an agent newer than an older server can
    tell it is older without trusting anything unsigned (2026-12-11)."""
    published = _published(client)
    assert published.seals("/api/host/register")
    assert published.seals("/api/agent/auth")
    assert published.seals("/api/agent/backup-key")
    assert published.token_in_channel()
