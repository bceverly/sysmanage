# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Run scan asks the host for fresh compliance evidence first.

beast's sshd was fixed, and Run scan still failed CIS-5.2.2 on evidence from
before the fix; the agent's next cycle sent the new setting two minutes later
(production, 2026-11-30)."""

import uuid
from datetime import datetime
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api import compliance_evidence_refresh as api
from backend.auth.auth_bearer import require_authenticated_user
from backend.persistence import models
from backend.persistence.db import Base
from backend.persistence.partitions import get_tenant_db
from backend.services import compliance_evidence_refresh as refresh
from backend.websocket.messages import CommandType

NOW = datetime(2026, 11, 30, 22, 26, 0)
QUEUE = "backend.services.config_mgmt_dispatch.queue_command"
SUPPORTS = "backend.services.agent_capability_service.host_supports"


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _host(db, active=True, approved=True):
    host = models.Host(
        id=uuid.uuid4(), fqdn="beast.example.invalid", active=active,
        approval_status="approved" if approved else "pending",
    )  # fmt: skip
    db.add(host)
    db.commit()
    return host


def _evidence(db, host, received):
    db.add(models.HostComplianceEvidence(
        host_id=host.id, sections="{}", collected_at=received, received_at=received,
    ))  # fmt: skip
    db.commit()


def test_an_agent_with_the_command_is_asked_now(db):
    host = _host(db)
    _evidence(db, host, datetime(2026, 11, 30, 18, 2, 31))
    with patch(SUPPORTS, return_value=True) as supports, patch(
        QUEUE, return_value="cmd-1"
    ) as queue:
        answer = refresh.request(db, host, now=NOW)
    supports.assert_called_once_with(host, CommandType.COLLECT_COMPLIANCE_EVIDENCE)
    queue.assert_called_once_with(
        db, host.id, CommandType.COLLECT_COMPLIANCE_EVIDENCE, {}
    )
    assert answer["requested"] is True and answer["command_id"] == "cmd-1"
    assert answer["requested_at"] == "2026-11-30T22:26:00Z"
    # The stale evidence the caller must wait past.
    assert answer["received_at"] == "2026-11-30T18:02:31Z"
    assert answer["wait_seconds"] == refresh.WAIT_SECONDS


@pytest.mark.parametrize("supported", [False, None])
def test_an_agent_without_the_command_is_not_asked(db, supported):
    # None = an older agent that never advertised: it would answer
    # "unknown command" and the caller would wait for nothing.
    host = _host(db)
    with patch(SUPPORTS, return_value=supported), patch(QUEUE) as queue:
        answer = refresh.request(db, host, now=NOW)
    queue.assert_not_called()
    assert answer["requested"] is False
    assert answer["reason"] == refresh.REASON_UNSUPPORTED


def test_an_inactive_host_is_not_asked(db):
    host = _host(db, active=False)
    with patch(SUPPORTS, return_value=True), patch(QUEUE) as queue:
        answer = refresh.request(db, host, now=NOW)
    queue.assert_not_called()
    assert answer["reason"] == refresh.REASON_INACTIVE


def test_status_without_evidence(db):
    host = _host(db)
    assert refresh.status(db, host) == {
        "host_id": str(host.id), "collected_at": None, "received_at": None,
    }  # fmt: skip


def _client(db):
    app = FastAPI()
    app.include_router(api.router, prefix="/api/v1")
    app.dependency_overrides[get_tenant_db] = lambda: db
    app.dependency_overrides[require_authenticated_user] = object
    for dep in api.router.dependencies:
        app.dependency_overrides[dep.dependency] = lambda: None
    return app


def test_the_routes(db):
    host = _host(db)
    _evidence(db, host, datetime(2026, 11, 30, 22, 28, 31))
    app = _client(db)
    client = TestClient(app)
    with patch(SUPPORTS, return_value=True), patch(QUEUE, return_value="c"):
        posted = client.post(f"/api/v1/host/{host.id}/compliance-evidence/refresh")
    assert posted.status_code == 200 and posted.json()["requested"] is True
    got = client.get(f"/api/v1/host/{host.id}/compliance-evidence")
    assert got.json()["received_at"] == "2026-11-30T22:28:31Z"
    assert (
        client.get(f"/api/v1/host/{uuid.uuid4()}/compliance-evidence").status_code
        == 404
    )
    assert client.get("/api/v1/host/not-a-uuid/compliance-evidence").status_code == 404


def test_a_pending_host_is_not_found(db):
    host = _host(db, approved=False)
    client = TestClient(_client(db))
    assert client.get(f"/api/v1/host/{host.id}/compliance-evidence").status_code == 404


def test_the_router_is_registered():
    from backend.startup import route_registration  # noqa: PLC0415

    with open(route_registration.__file__, encoding="utf-8") as handle:
        source = handle.read()
    assert "compliance_evidence_refresh.router" in source
