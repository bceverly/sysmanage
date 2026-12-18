# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A request the four-eyes rate hold stops has written nothing (Bryan's
decision 24, 2026-12-18).

The rate hold (services/fleet_rate_hold) raises ``RateHeld`` at the enqueue
of a command, the request's session rolls back and approving replays the
request.  A route that committed something BEFORE it queued kept that write
when held, and the replay wrote it again.  This walks every route that
queues a command to an agent -- the list comes from the command inventory's
sender scan (tests/command_route_requests.py), never a hand list, so a new
command route is covered the day it is written -- with the hold forced on,
and proves a held request left no committed change in the database.

Each request is built from the application's OpenAPI schema and sent through
the whole application with a real signed token, as a user holding every
role, against a privileged host with a current agent.  A route the built
request does not take as far as its command (a 404 for a missing object, a
platform it refuses) is not held and so not judged here; the routes fixed
for this decision that the walk cannot reach have their own tests in
tests/test_fleet_rate_hold_fixes.py.
"""

# pylint: disable=redefined-outer-name,unused-argument

import uuid
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from backend.auth.auth_handler import sign_jwt
from backend.licensing.license_service import license_service
from backend.licensing.module_loader import module_loader
from backend.main import app
from backend.persistence import models
from backend.persistence.db import Base
from backend.services import backup_tag_policies, fleet_rate_hold
from tests.command_route_requests import (
    HostRef,
    RequestBuilder,
    app_routes_for,
    command_routes,
)
from tests.test_command_route_authorization import Users

FQDN = "held.example.com"
# The fewest routes the walk must see held: a walk that holds nothing would
# pass (44 of the scan's routes were held on 2026-12-18).
MIN_HELD = 40

# Writes a held request may leave, by table: (column, value, why).  Anything
# else a held request committed fails the walk.
ALLOWED = {
    "audit_log": (
        "entity_type",
        "api_request",
        "the generic audit entry of the attempt (startup/audit_trail_middleware) "
        "is written after the 202 answer: it records that the request was made "
        "and held, and repeats no change when the approval replays it",
    ),
}


class Held:
    """Every request the forced hold stopped, by path."""

    def __init__(self):
        self.paths = []

    def store(self, ctx, hosts, whole=False):
        """Stand-in for fleet_rate_hold.store_held (no Pro+ engine here)."""
        self.paths.append(ctx.path)
        return {"status": "awaiting_approval", "hosts": hosts, "whole": whole}


def _counting(ctx):
    return ctx is not None and not ctx.approved and not ctx.judged


def _past(_db, _ctx, _principal, hosts, _now):
    raise fleet_rate_hold.RateHeld(len(hosts))


@pytest.fixture
def forced_hold(monkeypatch):
    """Four-eyes on with a threshold every command crosses: the first
    command a request queues -- or ``hold_before_commit`` checks -- is held.
    Every license gate is open and every Pro+ engine is a stand-in."""
    held = Held()
    monkeypatch.setattr(
        "backend.auth.session_state.session_is_live", lambda payload: True
    )
    patches = [
        patch.object(fleet_rate_hold, "_counting", _counting),
        patch.object(fleet_rate_hold, "_raise_past_threshold", _past),
        patch.object(fleet_rate_hold, "store_held", held.store),
        patch.object(license_service, "has_feature", return_value=True),
        patch.object(license_service, "has_module", return_value=True),
        patch.object(module_loader, "is_module_loaded", return_value=True),
        patch.object(module_loader, "get_module", return_value=MagicMock()),
        patch.object(backup_tag_policies, "engine_loaded", return_value=True),
    ]
    for item in patches:
        item.start()
    try:
        yield held
    finally:
        for item in reversed(patches):
            item.stop()


def session_on(engine):
    """A plain session on the test database."""
    return sessionmaker(autocommit=False, autoflush=False, bind=engine)()


def seed_host(engine, fqdn=FQDN, **fields) -> str:
    """An approved, privileged Ubuntu host with a current agent."""
    values = {
        "id": uuid.uuid4(),
        "fqdn": fqdn,
        "ipv4": "192.0.2.60",
        "active": True,
        "platform": "Linux",
        "platform_release": "Ubuntu 24.04",
        "approval_status": "approved",
        "is_agent_privileged": True,
        "agent_version": "99.0.0.0",
    }
    values.update(fields)
    with session_on(engine) as session:
        session.add(models.Host(**values))
        session.commit()
    return str(values["id"])


def snapshot(engine) -> dict:
    """Every committed row of every table, less the allowed writes."""
    rows = {}
    with engine.connect() as conn:
        for table in Base.metadata.sorted_tables:
            query = select(table)
            allowed = ALLOWED.get(table.name)
            if allowed is not None:
                query = query.where(table.c[allowed[0]] != allowed[1])
            rows[table.name] = {repr(tuple(row)) for row in conn.execute(query)}
    return rows


def changes(before: dict, after: dict) -> dict:
    """``{table: (added, removed)}`` for each table whose rows changed."""
    found = {}
    for name, rows in after.items():
        added = len(rows - before.get(name, set()))
        removed = len(before.get(name, set()) - rows)
        if added or removed:
            found[name] = (added, removed)
    return found


def signed_in(engine) -> dict:
    """The headers of a user holding every role."""
    token = sign_jwt(Users(engine).without(set()))
    return {"Authorization": f"Bearer {token}"}


def test_a_held_command_route_has_written_nothing(engine, forced_hold):
    headers = signed_in(engine)
    host = seed_host(engine)
    openapi = app.openapi()
    client = TestClient(app, raise_server_exceptions=False)
    failures, held = [], 0
    for route in command_routes():
        app_route = app_routes_for(app, route)[0]
        method, url, query, body = RequestBuilder(openapi, HostRef(host, FQDN)).build(
            app_route
        )
        before = snapshot(engine)
        count = len(forced_hold.paths)
        response = client.request(method, url, params=query, json=body, headers=headers)
        if len(forced_hold.paths) == count:
            continue  # not held: the built request never reached its command
        held += 1
        written = changes(before, snapshot(engine))
        if response.status_code != 202 or written:
            failures.append(
                f"{route.label} ({route.where}): {response.status_code} {written}"
            )
    assert not failures, (
        f"{len(failures)} of {held} held requests kept a committed write:\n"
        + "\n".join(failures)
    )
    assert held >= MIN_HELD, f"only {held} command routes were held"


def test_every_allowed_write_says_why():
    assert all(str(why).strip() for _column, _value, why in ALLOWED.values())
