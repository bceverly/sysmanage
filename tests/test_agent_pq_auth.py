# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An agent's proof of its own ML-DSA key at /agent/auth (agent_pq_auth)."""

# pylint: disable=redefined-outer-name,protected-access

import base64
import time
import uuid
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.persistence import models
from backend.persistence.db import Base
from backend.security import agent_pq_auth, pq_channel, signed_command

if not pq_channel.supported():
    pytest.skip("no ML-KEM / ML-DSA here", allow_module_level=True)

HOST = str(uuid.uuid4())
TOKEN = "the-host-token"


@pytest.fixture
def make():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine)
    with maker() as session:
        session.add(models.Host(id=uuid.UUID(HOST), fqdn="a.example", host_token=TOKEN))
        session.commit()
    with patch.object(
        agent_pq_auth, "_session_for", lambda _host: maker()
    ), patch.object(
        agent_pq_auth,
        "verified_host_id",
        lambda claim, token: HOST if (claim, token) == (HOST, TOKEN) else None,
    ):
        yield maker
    engine.dispose()


def _key():
    return pq_channel.modules()[1].MLDSA87PrivateKey.generate()


def _headers(key, host=HOST, when=None, token=TOKEN):
    when = int(time.time()) if when is None else when
    return {
        "x-host-id": host,
        "x-host-token": token,
        "x-agent-pq-key": base64.b64encode(
            key.public_key().public_bytes_raw()
        ).decode(),
        "x-agent-pq-proof": base64.b64encode(
            key.sign(signed_command.auth_proof_bytes(host, when))
        ).decode(),
        "x-agent-pq-time": str(when),
    }


def _stored(make):
    with make() as session:
        return session.query(models.Host.agent_pq_key).scalar()


def test_the_first_valid_proof_records_the_key(make):
    key = _key()
    assert agent_pq_auth.check(_headers(key)) is None
    assert _stored(make) == _headers(key)["x-agent-pq-key"]


def test_after_that_the_host_token_alone_is_refused(make):
    key = _key()
    agent_pq_auth.check(_headers(key))
    refusal = agent_pq_auth.check({"x-host-id": HOST, "x-host-token": TOKEN})
    assert refusal.status_code == 403
    assert b"agent_pq_proof_required" in refusal.body
    assert agent_pq_auth.check(_headers(key)) is None


def test_another_key_cannot_take_over(make):
    agent_pq_auth.check(_headers(_key()))
    assert agent_pq_auth.check(_headers(_key())).status_code == 403


def test_a_stale_proof_is_refused(make):
    key = _key()
    agent_pq_auth.check(_headers(key))
    old = int(time.time()) - signed_command.MAX_AUTH_SKEW_SECONDS - 5
    assert agent_pq_auth.check(_headers(key, when=old)).status_code == 403


def test_a_proof_without_the_host_token_records_nothing(make):
    assert agent_pq_auth.check(_headers(_key(), token="wrong")) is None
    assert _stored(make) is None


def test_old_agents_without_a_proof_keep_working(make):
    assert agent_pq_auth.check({"x-host-id": HOST, "x-host-token": TOKEN}) is None
    assert _stored(make) is None


def test_issue_answers_only_after_the_check(make):
    key = _key()
    agent_pq_auth.check(_headers(key))
    calls = []

    def issue_fn(*args):
        calls.append(args)
        return {"connection_token": "t"}

    refused = agent_pq_auth.issue(
        issue_fn, None, {"x-host-id": HOST, "x-host-token": TOKEN}
    )
    assert refused.status_code == 403 and not calls
    assert agent_pq_auth.issue(issue_fn, None, _headers(key)) == {
        "connection_token": "t"
    }


def test_forget_lets_a_host_enroll_again(make, capsys):
    agent_pq_auth.check(_headers(_key()))
    assert agent_pq_auth.main(["--forget", HOST]) == 0
    assert _stored(make) is None
    assert agent_pq_auth.main(["--forget", HOST]) == 1
    assert "no post-quantum identity key" in capsys.readouterr().err
    new = _key()
    assert agent_pq_auth.check(_headers(new)) is None
    assert _stored(make) == _headers(new)["x-agent-pq-key"]


def test_the_upgrade_lane_never_enrolls_a_key(make):
    """A plain /agent/auth while the channel is required (enroll=False): a
    middleman could offer its own key, so nothing is recorded -- but an
    enrolled host still has to prove its key there."""
    key = _key()
    assert agent_pq_auth.check(_headers(key), enroll=False) is None
    assert _stored(make) is None
    agent_pq_auth.check(_headers(key))
    refusal = agent_pq_auth.check(
        {"x-host-id": HOST, "x-host-token": TOKEN}, enroll=False
    )
    assert refusal.status_code == 403
