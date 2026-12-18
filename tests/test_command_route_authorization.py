# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every route that queues a command to an agent refuses who it must.

ROADMAP 28.5, "Authorization on every endpoint that reaches a host".  The
routes come from the command inventory's static sender scan
(scripts/command_inventory_senders.py), never a hand list, so a new
command-sending route is tested the day it is written:

  (a) a logged-in user holding every role EXCEPT the ones the route checks
      gets 403 and no command is queued.  Routes in
      security/login-only-routes.yaml need a login only and are left out.
  (b) a user of tenant A who holds every role, naming a host of tenant B,
      gets 404 when the host is named in the path, and in every case no
      command reaches tenant B's host.

Each request is built from the application's OpenAPI schema
(tests/command_route_requests.py), so it passes FastAPI's validation and
reaches the handler.  The requests go through the whole application with a
real signed token: the role checks run as they do in production.  Every
license gate is open and every Pro+ engine is a stand-in, so an engine-backed
route is judged on its role check, not on the missing engine.

The routes run in one loop per property (not one parametrized test each):
the scan reads all of backend/ and would otherwise run on every xdist worker
at collection.  A failure lists every route that failed.
"""

# pylint: disable=redefined-outer-name,unused-argument

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.auth.auth_handler import sign_jwt
from backend.config import config
from backend.licensing.license_service import license_service
from backend.licensing.module_loader import module_loader
from backend.main import app
from backend.persistence import db as db_module
from backend.persistence import models, partitions
from backend.persistence.db import Base
from backend.security.roles import SecurityRoles
from backend.services import backup_tag_policies, host_tenant_index
from backend.websocket.connection_manager import ConnectionManager
from backend.websocket.queue_operations import QueueOperations
from tests.command_route_requests import (
    HostRef,
    RequestBuilder,
    app_routes_for,
    command_routes,
)

TENANT_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
TENANT_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
MY_FQDN = "mine.example.com"
THEIR_FQDN = "theirs.example.com"
SEND_METHODS = (
    "send_to_agent",
    "send_to_hostname",
    "send_to_host",
    "broadcast_to_all",
    "broadcast_to_platform",
    "broadcast_to_tagged",
)
# The fewest routes the scan must find: a scan that silently finds nothing
# would make every test below pass (136 server routes on 2026-12-17).
MIN_ROUTES = 100

# Routes (a) cannot judge, keyed "(label, where)" as the scan reports them,
# each with the reason.  Empty: every role-checked route is covered.  An
# entry naming a route the scan no longer finds fails
# test_every_skip_entry_names_a_live_route.
SKIP_NO_ROLE: dict = {}
# Routes (b) cannot judge, the same way.
SKIP_TENANCY: dict = {}


@pytest.fixture(scope="module")
def routes():
    """The scan runs once for the module (it reads all of backend/)."""
    return command_routes()


@pytest.fixture(scope="module")
def openapi():
    """The application's OpenAPI document, the source of every request."""
    return app.openapi()


def _session(engine):
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)()


def _seed_host(engine, fqdn):
    host_id = uuid.uuid4()
    with _session(engine) as session:
        session.add(
            models.Host(
                id=host_id,
                fqdn=fqdn,
                ipv4="192.0.2.50",
                active=True,
                platform="Linux",
                platform_release="Ubuntu 24.04",
                approval_status="approved",
            )
        )
        session.commit()
    return str(host_id)


def _queued_rows(engine):
    with _session(engine) as session:
        return session.query(models.MessageQueue).count()


class Users:
    """Users on the main database, each holding every role but some."""

    def __init__(self, engine):
        self.engine = engine
        self.made = {}
        self.role_ids = {role: uuid.uuid4() for role in SecurityRoles}
        with _session(engine) as session:
            group = models.SecurityRoleGroup(
                id=uuid.uuid4(), name="All", description=""
            )
            session.add(group)
            session.add_all(
                models.SecurityRole(
                    id=role_id, name=role.value, description="", group_id=group.id
                )
                for role, role_id in self.role_ids.items()
            )
            session.commit()

    def without(self, missing) -> str:
        """The login of a user holding every role except ``missing``."""
        key = frozenset(missing)
        if key not in self.made:
            userid = f"user-{len(self.made)}@example.com"
            with _session(self.engine) as session:
                user = models.User(userid=userid, active=True, is_admin=False)
                session.add(user)
                session.flush()
                session.add_all(
                    models.UserSecurityRole(user_id=user.id, role_id=role_id)
                    for role, role_id in self.role_ids.items()
                    if role not in key
                )
                session.commit()
            self.made[key] = userid
        return self.made[key]


class Recorder:
    """Every command queued or sent while it is installed."""

    def __init__(self):
        self.queued = []

    def enqueue(self, _ops, *args, **kwargs):
        """Stand-in for QueueOperations.enqueue_message."""
        self.queued.append((args, kwargs))
        return str(uuid.uuid4())

    def sender(self, name):
        """Stand-in for one ConnectionManager send method."""

        async def send(_manager, *args, **kwargs):
            self.queued.append(((name,) + args, kwargs))
            return True

        return send


def _started(patches):
    for item in patches:
        item.start()
    return patches


def _stopped(patches):
    for item in reversed(patches):
        item.stop()


@pytest.fixture
def recorder():
    """Record (and so stop) every enqueue and every direct send."""
    found = Recorder()
    patches = _started(
        [patch.object(QueueOperations, "enqueue_message", found.enqueue)]
        + [
            patch.object(ConnectionManager, name, found.sender(name))
            for name in SEND_METHODS
        ]
    )
    try:
        yield found
    finally:
        _stopped(patches)


@pytest.fixture
def licensed():
    """Every license gate open and every Pro+ engine present (a stand-in), so
    a request gets as far as the role check, as on a licensed server."""
    patches = _started(
        [
            patch.object(license_service, "has_feature", return_value=True),
            patch.object(license_service, "has_module", return_value=True),
            patch.object(module_loader, "is_module_loaded", return_value=True),
            patch.object(module_loader, "get_module", return_value=MagicMock()),
            patch.object(backup_tag_policies, "engine_loaded", return_value=True),
        ]
    )
    try:
        yield
    finally:
        _stopped(patches)


def _fresh_engine():
    eng = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=eng)
    return eng


@pytest.fixture
def two_tenants(engine, monkeypatch):
    """Multi-tenancy on, with two tenant databases besides the main one (which
    keeps the users), and the licensed seam stood in the way
    tests/test_tenant_isolation.py does it: a tenant id resolves to its own
    database and a host to the tenant it is bound to."""
    by_tenant = {TENANT_A: _fresh_engine(), TENANT_B: _fresh_engine()}
    bindings: dict = {}
    monkeypatch.setattr(config, "is_multitenancy_enabled", lambda: True)

    def resolve(partition=partitions.PARTITION_TENANT, tenant_id=None):
        if partition == partitions.PARTITION_TENANT and tenant_id is not None:
            return by_tenant[str(tenant_id)]
        return db_module.get_engine()

    monkeypatch.setattr(partitions, "resolve_engine", resolve)
    monkeypatch.setattr(
        host_tenant_index, "tenant_for_host", lambda host: bindings.get(str(host))
    )
    try:
        yield SimpleNamespace(engines=by_tenant, bindings=bindings)
    finally:
        for eng in by_tenant.values():
            eng.dispose()


@pytest.fixture(autouse=True)
def _sessions_are_live(monkeypatch):
    """Not a session test (28.5 liveness is tests/test_sessions_28_5.py):
    the tokens here name users and tenants this test does not register."""
    monkeypatch.setattr(
        "backend.auth.session_state.session_is_live", lambda payload: True
    )


def _client():
    return TestClient(app, raise_server_exceptions=False)


def _call(client, request, userid, tenant_id=None):
    method, url, query, body = request
    token = sign_jwt(userid, tenant_id=tenant_id)
    return client.request(
        method,
        url,
        params=query,
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )


def _roles_of(route) -> set:
    """The SecurityRoles the scan saw the route check."""
    names = SecurityRoles.__members__
    return {names[name] for name in route.roles if name in names}


def _describe(route, path, response) -> str:
    return (
        f"{route.label} ({route.where}) as {path}: "
        f"{response.status_code} {response.text[:200]}"
    )


def _sent(recorder, before, *needles) -> list:
    """What was queued or sent since ``before`` that names any of ``needles``
    (everything when none is given)."""
    found = recorder.queued[before:]
    if needles:
        found = [item for item in found if any(n in repr(item) for n in needles)]
    return found


# -- the route list itself ---------------------------------------------------


def test_the_scan_finds_the_command_routes_and_each_is_served(routes):
    assert len(routes) >= MIN_ROUTES, (
        f"the sender scan found only {len(routes)} command-sending routes; "
        "a scan that finds nothing would make every test here pass"
    )
    unserved = [f"{r.label} ({r.where})" for r in routes if not app_routes_for(app, r)]
    assert not unserved, "the application serves no route for:\n" + "\n".join(unserved)


def test_every_skip_entry_names_a_live_route(routes):
    live = {(route.label, route.where) for route in routes}
    skipped = list(SKIP_NO_ROLE.items()) + list(SKIP_TENANCY.items())
    stale = [key for key, _reason in skipped if key not in live]
    assert not stale, f"skip entries for routes the scan no longer finds: {stale}"
    assert all(str(reason).strip() for _key, reason in skipped)


# -- (a) a user without the role ---------------------------------------------


def _refusal_problem(route, path, response, queued) -> str:
    """Why the answer is not a permission refusal with nothing queued, or ""."""
    if response.status_code != 403:
        return _describe(route, path, response)
    if "WWW-Authenticate" in response.headers:
        return "refused the login, not the role: " + _describe(route, path, response)
    if queued:
        return f"queued although refused: {route.label} ({route.where}): {queued}"
    return ""


def test_a_user_without_the_routes_role_is_refused(
    engine, routes, openapi, recorder, licensed
):
    users = Users(engine)
    my_host = _seed_host(engine, MY_FQDN)
    client = _client()
    judged = [
        r for r in routes if not r.login_only and (r.label, r.where) not in SKIP_NO_ROLE
    ]
    failures = []
    for route in judged:
        app_route = app_routes_for(app, route)[0]
        request = RequestBuilder(openapi, HostRef(my_host, MY_FQDN)).build(app_route)
        # No role the scan can name (a check behind a guard it cannot read):
        # a user with no roles at all.
        missing = _roles_of(route) or set(SecurityRoles)
        before = len(recorder.queued)
        response = _call(client, request, users.without(missing))
        problem = _refusal_problem(
            route, app_route.path, response, _sent(recorder, before)
        )
        if problem:
            failures.append(problem)
    assert not failures, (
        f"{len(failures)} of {len(judged)} command-sending routes did not refuse "
        "a user without their role:\n" + "\n".join(failures)
    )
    assert _queued_rows(engine) == 0, "a refused request left a message_queue row"


# -- (b) another tenant's host -----------------------------------------------


def _tenancy_problem(route, path, response, host, reached) -> str:
    """Why the answer let tenant A reach tenant B's host, or ""."""
    if reached:
        return f"queued for tenant B's host: {route.label} ({route.where}): {reached}"
    if response.status_code >= 500:
        return _describe(route, path, response)
    if "path" in host.named_in and response.status_code != 404:
        return "not 404: " + _describe(route, path, response)
    return ""


def test_another_tenants_host_is_not_found(
    engine, routes, openapi, recorder, licensed, two_tenants
):
    every_role = Users(engine).without(set())
    their_host = _seed_host(two_tenants.engines[TENANT_B], THEIR_FQDN)
    two_tenants.bindings[their_host] = TENANT_B
    client = _client()
    judged = [r for r in routes if (r.label, r.where) not in SKIP_TENANCY]
    failures, named = [], 0
    for route in judged:
        app_route = app_routes_for(app, route)[0]
        host = HostRef(their_host, THEIR_FQDN)
        request = RequestBuilder(openapi, host).build(app_route)
        before = len(recorder.queued)
        response = _call(client, request, every_role, TENANT_A)
        reached = _sent(recorder, before, their_host, THEIR_FQDN)
        named += bool(host.named_in)
        problem = _tenancy_problem(route, app_route.path, response, host, reached)
        if problem:
            failures.append(problem)
    assert not failures, (
        f"{len(failures)} of {len(judged)} command-sending routes let tenant A "
        "reach tenant B's host:\n" + "\n".join(failures)
    )
    assert named >= MIN_ROUTES // 2, f"only {named} requests named tenant B's host"
    assert _queued_rows(two_tenants.engines[TENANT_B]) == 0
