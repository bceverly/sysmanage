# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A redeemed re-enroll code clears exactly what pinned the old agent's
identity (host token, client certificate, post-quantum identity key), so the
rebuilt agent with a new key connects; an unredeemed code clears nothing
(ROADMAP 28.4, decision 2 of 2026-12-18)."""

# pylint: disable=redefined-outer-name

import uuid
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.persistence import models
from backend.persistence.db import Base
from backend.security import agent_pq_auth, agent_reenroll, pq_channel
from tests.test_agent_pq_auth import _headers, _key

if not pq_channel.supported():
    pytest.skip("no ML-KEM / ML-DSA here", allow_module_level=True)

HOST = str(uuid.uuid4())
OLD_TOKEN = "the-old-host-token"


@pytest.fixture
def make():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine)
    with maker() as session:
        session.add(
            models.Host(
                id=uuid.UUID(HOST),
                fqdn="rebuilt.example",
                host_token=OLD_TOKEN,
                client_certificate="OLD CERT",
                certificate_serial="01",
            )
        )
        session.commit()

    def verified(claim, token):
        with maker() as session:
            host = session.get(models.Host, uuid.UUID(claim))
            return claim if host is not None and host.host_token == token else None

    with patch.object(agent_pq_auth, "_session_for", lambda _h: maker()), patch.object(
        agent_pq_auth, "verified_host_id", verified
    ):
        yield maker
    engine.dispose()


def _host(session):
    return session.get(models.Host, uuid.UUID(HOST))


def test_a_reenrolled_host_with_a_new_identity_key_connects(make):
    old_key = _key()
    assert agent_pq_auth.check(_headers(old_key, host=HOST, token=OLD_TOKEN)) is None
    with make() as session:
        assert _host(session).agent_pq_key  # the old agent's key is pinned
        code, _expires = agent_reenroll.issue(_host(session), "admin@example.com")
        session.commit()

    new_key = _key()
    # Before the code is redeemed, the rebuilt agent's new key is refused.
    assert (
        agent_pq_auth.check(_headers(new_key, host=HOST, token=OLD_TOKEN)) is not None
    )

    with make() as session:
        host = _host(session)
        assert agent_reenroll.redeem(host, code) is True
        new_token = host.host_token
        session.commit()
    with make() as session:
        host = _host(session)
        assert host.agent_pq_key is None
        assert host.client_certificate is None and host.certificate_serial is None
        assert new_token != OLD_TOKEN

    assert agent_pq_auth.check(_headers(new_key, host=HOST, token=new_token)) is None
    with make() as session:
        assert _host(session).agent_pq_key == _headers(new_key)["x-agent-pq-key"]
    # The old agent, token and key, gets nothing any more.
    assert agent_pq_auth.check(_headers(old_key, host=HOST, token=OLD_TOKEN)) is None
    with make() as session:
        assert _host(session).agent_pq_key == _headers(new_key)["x-agent-pq-key"]


def test_a_code_that_is_not_redeemed_clears_nothing(make):
    key = _key()
    assert agent_pq_auth.check(_headers(key, host=HOST, token=OLD_TOKEN)) is None
    with make() as session:
        host = _host(session)
        agent_reenroll.issue(host, "admin@example.com")
        pinned = host.agent_pq_key
        assert agent_reenroll.redeem(host, "not-the-code") is False
        assert agent_reenroll.redeem(host, None) is False
        session.commit()
    with make() as session:
        host = _host(session)
        assert host.agent_pq_key == pinned
        assert host.host_token == OLD_TOKEN
        assert host.client_certificate == "OLD CERT"
    assert agent_pq_auth.check(_headers(_key(), host=HOST, token=OLD_TOKEN)) is not None
