# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""ROADMAP 28.4: the upgrade path to agent mutual TLS for an existing fleet.

``POST /api/v1/agent-certificates/request`` asks the agents on hosts that do
not present a valid certificate to request one now (and reconnect to present
it); hosts whose agent cannot (too old) are named.
"""

import types
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest

from backend.api import agent_mtls_settings
from backend.services import agent_capability_service, config_mgmt_dispatch


def _host(fqdn, serial=None, presented=True):
    now = datetime.utcnow()
    return types.SimpleNamespace(
        id=uuid.uuid4(),
        fqdn=fqdn,
        certificate_serial=serial,
        certificate_expires_at=now + timedelta(days=300) if serial else None,
        certificate_last_presented_at=now if presented else None,
    )


class _Query:
    def __init__(self, hosts):
        self.hosts = hosts

    def filter(self, *_args):
        return self

    def limit(self, _n):
        return self

    def all(self):
        return list(self.hosts)


class _Session:
    def __init__(self, hosts):
        self.hosts = hosts
        self.commits = 0

    def query(self, _model):
        return _Query(self.hosts)

    def commit(self):
        self.commits += 1


@pytest.fixture
def fleet(monkeypatch):
    hosts = {
        "ready": _host("ready.example.com", serial="1"),
        "none": _host("none.example.com"),
        "stale": _host("stale.example.com", serial="2", presented=False),
        "old": _host("old.example.com"),
    }
    session = _Session(list(hosts.values()))

    @contextmanager
    def _maker():
        yield session

    monkeypatch.setattr(agent_mtls_settings, "_tenant", lambda: None)
    monkeypatch.setattr(agent_mtls_settings, "request_sessionmaker", lambda _t: _maker)
    audits = []
    monkeypatch.setattr(
        agent_mtls_settings.AuditService, "log", lambda **kw: audits.append(kw)
    )
    queued = []

    def _queue(_db, host_id, command_type, parameters):
        if host_id == hosts["old"].id:
            raise agent_capability_service.UnsupportedCapabilityError(command_type)
        queued.append((host_id, command_type, parameters))
        return str(uuid.uuid4())

    monkeypatch.setattr(config_mgmt_dispatch, "queue_command", _queue)
    return types.SimpleNamespace(
        hosts=hosts, session=session, queued=queued, audits=audits
    )


def test_every_host_not_presenting_is_asked_and_old_agents_named(fleet):
    result = agent_mtls_settings.request_agent_certificates(
        agent_mtls_settings.CertificateRequestOrder(), user="ops@example.com"
    )
    asked = {host_id for host_id, _c, _p in fleet.queued}
    assert asked == {fleet.hosts["none"].id, fleet.hosts["stale"].id}
    assert {c for _h, c, _p in fleet.queued} == {"request_host_certificate"}
    assert result.requested == 2 and result.failed == 0
    assert [h.fqdn for h in result.agent_too_old] == ["old.example.com"]
    assert fleet.session.commits == 1
    assert fleet.audits[0]["username"] == "ops@example.com"
    assert fleet.audits[0]["details"]["requested"] == 2


def test_named_hosts_are_asked_even_when_presenting(fleet):
    """An admin may renew a presenting host on purpose (its _hosts_to_ask
    query is filtered by id in the database, stubbed here)."""
    fleet.session.hosts = [fleet.hosts["ready"]]
    result = agent_mtls_settings.request_agent_certificates(
        agent_mtls_settings.CertificateRequestOrder(host_ids=[fleet.hosts["ready"].id]),
        user="ops@example.com",
    )
    assert result.requested == 1


def test_a_queue_failure_is_counted_not_raised(fleet, monkeypatch):
    def _broken(*_a, **_k):
        raise RuntimeError("queue down")

    monkeypatch.setattr(config_mgmt_dispatch, "queue_command", _broken)
    result = agent_mtls_settings.request_agent_certificates(
        agent_mtls_settings.CertificateRequestOrder(), user="ops@example.com"
    )
    assert result.requested == 0 and result.failed == 3


def test_host_ids_must_be_uuids():
    with pytest.raises(ValueError):
        agent_mtls_settings.CertificateRequestOrder(host_ids=["web1; drop"])


def test_the_route_needs_manage_server_settings():
    from backend.main import app  # noqa: PLC0415

    routes = [
        r
        for r in app.routes
        if getattr(r, "path", "").endswith("/agent-certificates/request")
    ]
    assert routes, "route not mounted"
    # JWTBearer and role_required(MANAGE_SERVER_SETTINGS), as for the mode.
    names = [getattr(d.dependency, "__qualname__", "") for d in routes[0].dependencies]
    assert len(names) == 2 and any("role" in name for name in names), names
