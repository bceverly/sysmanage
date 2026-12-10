# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Requiring the post-quantum agent channel, and the fleet's view of it (28.23)."""

import uuid
from datetime import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.api import post_quantum_settings as api
from backend.persistence import models
from backend.services import post_quantum
from backend.websocket import pq_link


def _summary(authenticated=2, none=0, unknown=0, offered=True):
    return {
        "required": False,
        "hosts": {
            "post_quantum": 3,
            "classical": 0,
            "unknown": 0,
            "not_ready": [],
            "channel_authenticated": authenticated,
            "channel_none": none,
            "channel_unknown": unknown,
            "channel_not_ready": [],
        },
        "server_tls_library": "OpenSSL 3.5.9",
        "server_capable": True,
        "server_fips": False,
        "left_out": [],
        "channel": {"offered": offered, "required": False, "key_sha256": "ab" * 32},
    }


@pytest.fixture
def admin(monkeypatch):
    calls = []
    monkeypatch.setattr(api, "_admin", lambda _user: True)
    monkeypatch.setattr(post_quantum, "set_channel_required", calls.append)
    return calls


def _refusal(monkeypatch, summary, force=False):
    monkeypatch.setattr(post_quantum, "summary", lambda: summary)
    with pytest.raises(HTTPException) as caught:
        api.require_channel(api.RequireRequest(force=force), user="admin@x")
    return caught.value


def test_not_on_a_server_that_cannot_run_it(monkeypatch, admin):
    error = _refusal(monkeypatch, _summary(offered=False), force=True)
    assert error.detail["code"] == "channel_not_offered"
    assert not admin


def test_not_before_any_host_has_used_it(monkeypatch, admin):
    error = _refusal(monkeypatch, _summary(authenticated=0), force=True)
    assert error.detail["code"] == "no_channel_host"


def test_hosts_without_it_need_confirmation(monkeypatch, admin):
    error = _refusal(monkeypatch, _summary(none=1, unknown=2))
    assert error.detail["code"] == "hosts_not_ready" and error.detail["count"] == 3
    assert not admin
    api.require_channel(api.RequireRequest(force=True), user="admin@x")
    assert admin == [True]


def test_allow_again(monkeypatch, admin):
    monkeypatch.setattr(post_quantum, "summary", _summary)
    api.allow_without_channel(user="admin@x")
    assert admin == [False]


def test_only_an_administrator(monkeypatch):
    monkeypatch.setattr(api, "_admin", lambda _user: False)
    for call in (
        lambda: api.require_channel(api.RequireRequest(), user="u@x"),
        lambda: api.allow_without_channel(user="u@x"),
    ):
        with pytest.raises(HTTPException) as caught:
            call()
        assert caught.value.status_code == 403


def test_the_flag_is_created_and_removed(monkeypatch, tmp_path):
    flag = tmp_path / "tls" / "pq-channel-required"
    monkeypatch.setattr(pq_link, "required_flag_path", lambda: str(flag))
    post_quantum.set_channel_required(True)
    assert pq_link.required()
    post_quantum.set_channel_required(False)
    assert not pq_link.required()
    post_quantum.set_channel_required(False)  # idempotent


def test_the_flag_sits_beside_the_key_exchange_flag():
    assert pq_link.required_flag_path().endswith("tls/pq-channel-required") or (
        pq_link.required_flag_path().endswith("tls\\pq-channel-required")
    )


def test_the_fleet_counts_channels(monkeypatch):
    engine = create_engine("sqlite://")
    models.Host.__table__.create(engine)
    now = datetime(2026, 12, 9, 12, 0)
    session = sessionmaker(bind=engine)()
    for fqdn, channel in (
        ("a.lab", "authenticated"),
        ("b.lab", "none"),
        ("c.lab", None),
    ):
        session.add(
            models.Host(
                id=uuid.uuid4(),
                fqdn=fqdn,
                approval_status="approved",
                last_access=now,
                tls_group="X25519MLKEM768",
                active=True,
                pq_channel=channel,
            )
        )
    session.commit()
    monkeypatch.setattr(
        post_quantum,
        "iter_host_databases",
        lambda: iter([("bootstrap", None, session)]),
    )
    fleet = post_quantum.fleet(now)
    assert (
        fleet["channel_authenticated"],
        fleet["channel_none"],
        fleet["channel_unknown"],
    ) == (1, 1, 1)
    assert [row["fqdn"] for row in fleet["channel_not_ready"]] == ["b.lab", "c.lab"]
    assert fleet["channel_not_ready"][0]["pq_channel"] == "none"
    engine.dispose()


def test_the_summary_shows_the_key_agents_pin(monkeypatch):
    from cryptography.hazmat.primitives.asymmetric import (  # noqa: PLC0415
        mldsa,
    )

    from backend.security import pq_channel  # noqa: PLC0415

    if not pq_channel.supported():
        pytest.skip("no ML-DSA in this cryptography")
    key = mldsa.MLDSA87PrivateKey.generate()
    monkeypatch.setattr(pq_link, "_signing_key", lambda: key)
    summary = post_quantum.channel_summary()
    assert summary["offered"] is True
    assert summary["key_sha256"] == pq_channel.key_sha256(
        key.public_key().public_bytes_raw()
    )
