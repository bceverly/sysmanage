# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Who may use the multi-tenancy control plane (found 2026-12-24).

The control-plane router (in the licensed ``multitenancy_engine``) required
only a valid login.  Seventeen of its routes had no role check: listing and
creating global identities, creating, listing and revoking grants, a tenant's
email-domain allowlist, its database placement and provisioning, listing and
creating tenants, the migration banner and two backup views.  Any signed-in
user of any tenant could therefore create a grant to another tenant for
themselves -- cross-tenant privilege escalation -- or read every tenant's
users and coordinates.

Every route now requires the provisioning role (Manage Tenants).  The one
exception, ``GET /status``, answers every console but shows a caller without
the role no tenant facts.  These tests run against the compiled engine and
skip without it (see ``real_engine`` in tests/conftest.py)."""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import inspect
import uuid
from unittest.mock import MagicMock, patch

import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI, HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from backend.auth.auth_bearer import get_current_user
from backend.auth.auth_handler import sign_jwt
from backend.persistence.models import (
    TENANT_STATUS_ACTIVE,
    RegistryTenant,
    RegistryTenantEmailDomain,
    RegistryTenantPlacement,
    RegistryUser,
    RegistryUserTenantGrant,
    SecurityRole,
    SecurityRoleGroup,
    User,
    UserSecurityRole,
)
from backend.persistence.partitions import get_registry_db
from backend.security.roles import SecurityRoles

OPERATOR = "operator@sysmanage.example"
SOMEONE = "someone@acme.example"

# Routes that may answer a caller without the role.  Keep in step with
# EXCEPTIONS in the engine's test_multitenancy_route_authz.py.
OPEN_TO_EVERY_LOGIN = {("GET", "/control-plane/status")}


def _user(db_session, userid):
    user = User(
        userid=userid,
        hashed_password=PasswordHasher().hash(uuid.uuid4().hex),
        active=True,
        is_admin=False,
    )
    db_session.add(user)
    db_session.commit()
    return user


def _refuse_all_but_the_operator(current_user):
    if current_user != OPERATOR:
        raise HTTPException(status_code=403, detail="not the operator")


@pytest.fixture
def engine_mod(real_engine):
    """The engine with its role check answering for OPERATOR only."""
    with patch.object(
        real_engine,
        "_require_provision_admin",
        side_effect=_refuse_all_but_the_operator,
    ):
        yield real_engine


def _client(db_session, engine_mod, userid):
    app = FastAPI()
    app.include_router(engine_mod.get_multitenancy_engine_router(), prefix="/api/v1")

    def _registry():
        yield db_session

    app.dependency_overrides[get_registry_db] = _registry
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {sign_jwt(userid)}"})
    return client


@pytest.fixture
def seeded(db_session):
    """Both callers' accounts (a token is live only for an existing user),
    and a tenant with a user, a grant, an allowed domain and a placement."""
    _user(db_session, SOMEONE)
    _user(db_session, OPERATOR)
    tenant = RegistryTenant(name="Acme", slug="acme", status=TENANT_STATUS_ACTIVE)
    user = RegistryUser(email="member@acme.example")
    db_session.add_all([tenant, user])
    db_session.commit()
    grant = RegistryUserTenantGrant(user_id=user.id, tenant_id=tenant.id, role="admin")
    domain = RegistryTenantEmailDomain(tenant_id=tenant.id, domain="acme.example")
    placement = RegistryTenantPlacement(tenant_id=tenant.id, dbname="acme", tier="silo")
    db_session.add_all([grant, domain, placement])
    db_session.commit()
    stranger = RegistryUser(email="stranger@acme.example")
    db_session.add(stranger)
    db_session.commit()
    return {
        "tenant": str(tenant.id),
        "user": str(user.id),
        "stranger": str(stranger.id),
        "grant": str(grant.id),
        "domain": str(domain.id),
    }


# (method, path, body, what the operator gets).  Paths use the seeded ids.
FIXED_ROUTES = [
    ("get", "/control-plane/users", None, 200),
    ("post", "/control-plane/users", {"email": "new@acme.example"}, 201),
    (
        "post",
        "/control-plane/grants",
        {"user_id": "{stranger}", "tenant_id": "{tenant}", "role": "admin"},
        201,
    ),
    ("get", "/control-plane/grants", None, 200),
    ("delete", "/control-plane/grants/{grant}", None, 204),
    ("get", "/control-plane/tenants/{tenant}/email-domains", None, 200),
    (
        "post",
        "/control-plane/tenants/{tenant}/email-domains",
        {"domain": "globex.example"},
        201,
    ),
    ("delete", "/control-plane/tenants/{tenant}/email-domains/{domain}", None, 204),
    ("get", "/control-plane/tenants", None, 200),
    ("post", "/control-plane/tenants", {"name": "Globex", "slug": "globex"}, 201),
    (
        "put",
        "/control-plane/tenants/{tenant}/placement",
        {"dbname": "acme2", "tier": "silo"},
        200,
    ),
    ("get", "/control-plane/tenants/{tenant}/placement", None, 200),
    ("post", "/control-plane/tenants/{tenant}/provision", None, 200),
    ("get", "/control-plane/migration-status", None, 200),
    ("get", "/control-plane/tenants/{tenant}/backups", None, 200),
    ("get", "/control-plane/backups/status", None, 200),
]


def _fill(value, ids):
    if isinstance(value, str):
        return value.format(**ids)
    if isinstance(value, dict):
        return {k: _fill(v, ids) for k, v in value.items()}
    return value


def _call(client, method, path, body, ids):
    kwargs = {"json": _fill(body, ids)} if body is not None else {}
    with patch(
        "backend.services.tenant_provisioning.provision_tenant_database",
        return_value="rev1",
    ), patch(
        "backend.services.migration_status.pending_tenant_migrations",
        return_value={"tenants_pending": 1, "tenant_slugs": ["acme"]},
    ):
        return getattr(client, method)("/api/v1" + _fill(path, ids), **kwargs)


@pytest.mark.parametrize(
    "method, path, body, operator_status",
    FIXED_ROUTES,
    ids=[f"{m.upper()} {p}" for m, p, _b, _s in FIXED_ROUTES],
)
def test_a_signed_in_user_without_the_role_is_refused(
    engine_mod, db_session, seeded, method, path, body, operator_status
):
    client = _client(db_session, engine_mod, SOMEONE)
    resp = _call(client, method, path, body, seeded)
    assert resp.status_code == 403, resp.text
    # Nothing changed: the grant, the domain and the tenant list are as seeded.
    assert db_session.query(RegistryUserTenantGrant).count() == 1
    assert db_session.query(RegistryTenantEmailDomain).count() == 1
    assert db_session.query(RegistryTenant).count() == 1
    assert db_session.query(RegistryUser).count() == 2


@pytest.mark.parametrize(
    "method, path, body, operator_status",
    FIXED_ROUTES,
    ids=[f"{m.upper()} {p}" for m, p, _b, _s in FIXED_ROUTES],
)
def test_the_operator_is_served(
    engine_mod, db_session, seeded, method, path, body, operator_status
):
    client = _client(db_session, engine_mod, OPERATOR)
    resp = _call(client, method, path, body, seeded)
    assert resp.status_code == operator_status, resp.text


def test_a_user_cannot_grant_themselves_another_tenant(engine_mod, db_session, seeded):
    """The escalation itself: create my identity, then a grant to Acme."""
    client = _client(db_session, engine_mod, SOMEONE)
    me = client.post("/api/v1/control-plane/users", json={"email": SOMEONE})
    grant = client.post(
        "/api/v1/control-plane/grants",
        json={"user_id": seeded["stranger"], "tenant_id": seeded["tenant"]},
    )
    assert (me.status_code, grant.status_code) == (403, 403)
    assert db_session.query(RegistryUserTenantGrant).count() == 1


def test_status_shows_a_user_without_the_role_no_tenant_facts(
    engine_mod, db_session, seeded
):
    with patch(
        "backend.config.config.is_self_service_provisioning_enabled", return_value=True
    ), patch(
        "backend.services.tenant_orchestration.is_provisioner_configured",
        return_value=True,
    ):
        someone = _client(db_session, engine_mod, SOMEONE).get(
            "/api/v1/control-plane/status"
        )
        operator = _client(db_session, engine_mod, OPERATOR).get(
            "/api/v1/control-plane/status"
        )
    assert someone.status_code == operator.status_code == 200
    assert someone.json()["tenant_count"] == 0
    assert someone.json()["provisioner_configured"] is False
    assert someone.json()["self_service_provisioning"] is True
    assert operator.json()["tenant_count"] == 1
    assert operator.json()["provisioner_configured"] is True


# ---------------------------------------------------------------------------
# The guard: every route the engine mounts, walked.
# ---------------------------------------------------------------------------


def _routes(engine_mod):
    router = engine_mod.get_multitenancy_engine_router()
    return [r for r in router.routes if isinstance(r, APIRoute)]


def _current_user_comes_from_the_token(route):
    """``current_user`` is resolved by ``get_current_user`` -- not a query
    parameter a caller could fill in."""
    return any(
        dep.name == "current_user" and dep.call is get_current_user
        for dep in route.dependant.dependencies
    )


def _arguments(route, db):
    args = {}
    for name in inspect.signature(route.endpoint).parameters:
        if name == "current_user":
            args[name] = SOMEONE
        elif name == "db":
            args[name] = db
        else:
            args[name] = MagicMock(name=name)
    return args


def test_every_route_requires_the_role_before_touching_the_registry(engine_mod):
    """Fails on any route -- today's or a new one -- that a signed-in user
    without the provisioning role can use.  The route is called directly as
    SOMEONE with a registry session that records any use."""
    routes = _routes(engine_mod)
    assert len(routes) == 37
    problems = []
    for route in routes:
        method = sorted(route.methods)[0]
        where = f"{method} {route.path}"
        if not _current_user_comes_from_the_token(route):
            problems.append(f"{where}: current_user is not from get_current_user")
            continue
        db = MagicMock(name="registry")
        try:
            result = route.endpoint(**_arguments(route, db))
        except HTTPException as exc:
            if exc.status_code != 403:
                problems.append(f"{where}: answered {exc.status_code}, not 403")
        else:
            if (method, route.path) not in OPEN_TO_EVERY_LOGIN:
                problems.append(f"{where}: served a caller without the role")
            elif getattr(result, "tenant_count", None) != 0:
                problems.append(f"{where}: showed tenant facts to a non-operator")
        if db.mock_calls:
            problems.append(f"{where}: used the registry before the role check")
    assert not problems, "\n".join(problems)


# ---------------------------------------------------------------------------
# The real role check, end to end, against users in the database.
# ---------------------------------------------------------------------------


def _give_role(db_session, userid, role_name):
    user = db_session.query(User).filter(User.userid == userid).one()
    group = SecurityRoleGroup(name=f"group-{uuid.uuid4().hex[:8]}")
    db_session.add(group)
    db_session.commit()
    role = SecurityRole(name=role_name, group_id=group.id)
    db_session.add(role)
    db_session.commit()
    db_session.add(UserSecurityRole(user_id=user.id, role_id=role.id))
    db_session.commit()


def test_the_real_role_check_refuses_a_user_and_serves_the_operator(
    real_engine, db_session, seeded
):
    _give_role(db_session, OPERATOR, SecurityRoles.MANAGE_TENANTS.value)
    body = {"user_id": seeded["stranger"], "tenant_id": seeded["tenant"]}

    refused = _client(db_session, real_engine, SOMEONE).post(
        "/api/v1/control-plane/grants", json=body
    )
    assert refused.status_code == 403, refused.text
    served = _client(db_session, real_engine, OPERATOR).post(
        "/api/v1/control-plane/grants", json=body
    )
    assert served.status_code == 201, served.text
