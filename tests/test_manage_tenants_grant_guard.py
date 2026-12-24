# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Only a holder of Manage Tenants can grant or remove it, and identity-provider
settings are readable only with the role that changes them (ROADMAP 28.5).

Security roles are server-wide: Edit User Security Roles alone let anyone give
any user (themselves included) Manage Tenants, the platform-operator role of a
multi-tenant server, by every path that writes roles -- the roles editor, an
invitation, or an identity-provider group mapping applied at sign-in.  And the
identity-provider reads needed only a login, so every tenant's SSO settings
showed to any user.
"""

# pylint: disable=redefined-outer-name,unused-argument,protected-access

import uuid
from unittest.mock import MagicMock, patch

import pytest

from backend.api import external_idp
from backend.auth.auth_bearer import get_current_user
from backend.main import app
from backend.persistence import models
from backend.security import manage_tenants_guard

MT_ROLE_ID = uuid.UUID("10000000-0000-0000-0000-0000000002a0")
OTHER = "View Report"
EDIT_ROLES = "Edit User Security Roles"
REFUSED = "Manage Tenants role can grant or remove it"


@pytest.fixture
def mt_role(client, session):
    """The test client seeds no Manage Tenants role: add it."""
    session.add(
        models.SecurityRole(
            id=MT_ROLE_ID,
            name="Manage Tenants",
            description="Manage Tenants",
            group_id=uuid.UUID("00000000-0000-0000-0000-000000000004"),
        )
    )
    session.commit()
    return MT_ROLE_ID


def _role_id(session, name):
    return session.query(models.SecurityRole).filter_by(name=name).one().id


def _user(session, userid, roles=(), is_admin=False):
    user = models.User(
        userid=userid, hashed_password="x", active=True, is_admin=is_admin
    )
    session.add(user)
    session.commit()
    for name in roles:
        session.add(
            models.UserSecurityRole(user_id=user.id, role_id=_role_id(session, name))
        )
    session.commit()
    return user


@pytest.fixture
def signed_in_as(client):
    """``signed_in_as(userid)`` -> headers for a request made as ``userid``
    (the test client already stands in for the token check)."""

    def sign_in(userid):
        app.dependency_overrides[get_current_user] = lambda: userid
        return {"Authorization": "Bearer test"}

    return sign_in


def _roles_of(session, user_id):
    session.expire_all()
    rows = session.query(models.UserSecurityRole).filter_by(user_id=user_id).all()
    return {row.role_id for row in rows}


# --------------------------------------------------------------------------- #
# PUT /security-roles/user/{id}
# --------------------------------------------------------------------------- #
class TestRolesEditor:
    def test_a_non_holder_cannot_grant_manage_tenants(
        self, client, session, mt_role, signed_in_as
    ):
        _user(session, "editor@example.com", roles=[EDIT_ROLES])
        target = _user(session, "target@example.com")
        response = client.put(
            f"/api/v1/security-roles/user/{target.id}",
            headers=signed_in_as("editor@example.com"),
            json={"role_ids": [str(mt_role)]},
        )
        assert response.status_code == 403, response.text
        assert REFUSED in response.json()["detail"]
        assert not _roles_of(session, target.id)

    def test_a_non_holder_cannot_grant_it_to_themselves(
        self, client, session, mt_role, signed_in_as
    ):
        me = _user(session, "editor@example.com", roles=[EDIT_ROLES])
        edit = _role_id(session, EDIT_ROLES)
        response = client.put(
            f"/api/v1/security-roles/user/{me.id}",
            headers=signed_in_as("editor@example.com"),
            json={"role_ids": [str(edit), str(mt_role)]},
        )
        assert response.status_code == 403, response.text
        assert _roles_of(session, me.id) == {edit}

    def test_a_non_holder_cannot_remove_manage_tenants(
        self, client, session, mt_role, signed_in_as
    ):
        _user(session, "editor@example.com", roles=[EDIT_ROLES])
        operator = _user(session, "operator@example.com", roles=["Manage Tenants"])
        response = client.put(
            f"/api/v1/security-roles/user/{operator.id}",
            headers=signed_in_as("editor@example.com"),
            json={"role_ids": []},
        )
        assert response.status_code == 403, response.text
        assert _roles_of(session, operator.id) == {mt_role}

    def test_a_non_holder_still_edits_other_roles(
        self, client, session, mt_role, signed_in_as
    ):
        _user(session, "editor@example.com", roles=[EDIT_ROLES])
        operator = _user(session, "operator@example.com", roles=["Manage Tenants"])
        edit = _role_id(session, EDIT_ROLES)
        response = client.put(
            f"/api/v1/security-roles/user/{operator.id}",
            headers=signed_in_as("editor@example.com"),
            json={"role_ids": [str(mt_role), str(edit)]},
        )
        assert response.status_code == 200, response.text
        assert _roles_of(session, operator.id) == {mt_role, edit}

    def test_a_holder_grants_and_removes_it(
        self, client, session, mt_role, signed_in_as
    ):
        _user(session, "holder@example.com", roles=[EDIT_ROLES, "Manage Tenants"])
        target = _user(session, "target@example.com")
        headers = signed_in_as("holder@example.com")
        url = f"/api/v1/security-roles/user/{target.id}"
        granted = client.put(url, headers=headers, json={"role_ids": [str(mt_role)]})
        assert granted.status_code == 200, granted.text
        assert _roles_of(session, target.id) == {mt_role}
        removed = client.put(url, headers=headers, json={"role_ids": []})
        assert removed.status_code == 200, removed.text
        assert not _roles_of(session, target.id)


# --------------------------------------------------------------------------- #
# POST /invitations
# --------------------------------------------------------------------------- #
@pytest.fixture
def quiet_invitations(session):
    """No mail leaves; yields a count of stored invitations."""
    with patch("backend.api.invitations.send_invitation_email"):
        yield lambda: session.query(models.UserInvitation).count()


class TestInvitations:
    def _invite(self, client, headers, **body):
        return client.post(
            "/api/v1/invitations",
            headers=headers,
            json={"email": "new@example.com", **body},
        )

    def test_a_non_holder_cannot_invite_with_manage_tenants(
        self, client, session, mt_role, signed_in_as, quiet_invitations
    ):
        _user(session, "adder@example.com", roles=["Add User"])
        response = self._invite(
            client, signed_in_as("adder@example.com"), role_ids=[str(mt_role)]
        )
        assert response.status_code == 403, response.text
        assert REFUSED in response.json()["detail"]
        assert quiet_invitations() == 0

    def test_a_non_administrator_cannot_invite_an_administrator(
        self, client, session, mt_role, signed_in_as, quiet_invitations
    ):
        _user(session, "adder@example.com", roles=["Add User"])
        response = self._invite(
            client, signed_in_as("adder@example.com"), is_admin=True
        )
        assert response.status_code == 403, response.text
        assert quiet_invitations() == 0

    def test_a_holder_invites_with_manage_tenants(
        self, client, session, mt_role, signed_in_as, quiet_invitations
    ):
        _user(session, "holder@example.com", roles=["Add User", "Manage Tenants"])
        response = self._invite(
            client, signed_in_as("holder@example.com"), role_ids=[str(mt_role)]
        )
        assert response.status_code == 200, response.text
        assert response.json()["role_ids"] == [str(mt_role)]
        assert quiet_invitations() == 1


# --------------------------------------------------------------------------- #
# Identity-provider group mappings
# --------------------------------------------------------------------------- #
@pytest.fixture
def idp_licensed():
    with patch.object(
        external_idp.module_loader, "get_module", return_value=MagicMock()
    ):
        yield


def _provider(session):
    row = models.ExternalIdpProvider(name="Corp LDAP", type="ldap")
    session.add(row)
    session.commit()
    return row


def _mappings(provider_id):
    return f"/api/idp-providers/{provider_id}/role-mappings"


class TestIdpMappings:
    def test_a_non_holder_cannot_map_a_group_to_manage_tenants(
        self, client, session, mt_role, signed_in_as, idp_licensed
    ):
        _user(session, "editor@example.com", roles=[EDIT_ROLES])
        headers = signed_in_as("editor@example.com")
        for spelling in ("Manage Tenants", "manage  tenants "):
            response = client.post(
                _mappings(uuid.uuid4()),
                headers=headers,
                json={"external_group": "ops", "role_name": spelling},
            )
            assert response.status_code == 403, response.text
            assert REFUSED in response.json()["detail"]
        assert session.query(models.IdpRoleMapping).count() == 0

    def test_a_non_holder_cannot_delete_a_manage_tenants_mapping(
        self, client, session, mt_role, signed_in_as, idp_licensed
    ):
        _user(session, "editor@example.com", roles=[EDIT_ROLES])
        provider_id = uuid.uuid4()
        row = models.IdpRoleMapping(
            provider_id=provider_id, external_group="ops", role_name="Manage Tenants"
        )
        session.add(row)
        session.commit()
        response = client.delete(
            f"{_mappings(provider_id)}/{row.id}",
            headers=signed_in_as("editor@example.com"),
        )
        assert response.status_code == 403, response.text
        assert session.query(models.IdpRoleMapping).count() == 1

    def test_a_holder_creates_and_deletes_one(
        self, client, session, mt_role, signed_in_as, idp_licensed
    ):
        _user(session, "holder@example.com", roles=[EDIT_ROLES, "Manage Tenants"])
        provider = _provider(session)
        headers = signed_in_as("holder@example.com")
        created = client.post(
            _mappings(provider.id),
            headers=headers,
            json={"external_group": "ops", "role_name": "Manage Tenants"},
        )
        assert created.status_code == 200, created.text
        deleted = client.delete(
            f"{_mappings(provider.id)}/{created.json()['id']}", headers=headers
        )
        assert deleted.status_code == 200, deleted.text
        assert session.query(models.IdpRoleMapping).count() == 0

    def test_a_non_holder_still_maps_other_roles(
        self, client, session, mt_role, signed_in_as, idp_licensed
    ):
        _user(session, "editor@example.com", roles=[EDIT_ROLES])
        provider = _provider(session)
        response = client.post(
            _mappings(provider.id),
            headers=signed_in_as("editor@example.com"),
            json={"external_group": "ops", "role_name": OTHER},
        )
        assert response.status_code == 200, response.text


class TestSignInGrantIsAudited:
    def test_a_sign_in_that_grants_manage_tenants_is_audited(self, session, mt_role):
        user = _user(session, "sso@example.com")
        external_idp._apply_role_mappings(
            session, user, ["Manage Tenants"], provider_id="prov-1"
        )
        session.commit()
        assert _roles_of(session, user.id) == {mt_role}
        audit = session.query(models.AuditLog).filter_by(entity_id=str(user.id)).one()
        assert audit.action_type == "PERMISSION_CHANGE"
        assert "Manage Tenants" in audit.description

    def test_an_already_held_role_is_not_audited_again(self, session, mt_role):
        user = _user(session, "sso@example.com", roles=["Manage Tenants"])
        external_idp._apply_role_mappings(
            session, user, ["Manage Tenants"], provider_id="prov-1"
        )
        session.commit()
        assert session.query(models.AuditLog).count() == 0

    def test_other_roles_are_not_audited(self, session, mt_role):
        user = _user(session, "sso@example.com")
        external_idp._apply_role_mappings(session, user, [OTHER], "prov-1")
        session.commit()
        assert session.query(models.AuditLog).count() == 0


# --------------------------------------------------------------------------- #
# Identity-provider reads
# --------------------------------------------------------------------------- #
IDP_READS = (
    "/api/v1/idp-providers",
    "/api/v1/idp-providers/{id}",
    "/api/idp-providers/{id}/role-mappings",
    "/api/v1/settings/idp",
)


@pytest.mark.parametrize("path", IDP_READS)
def test_idp_reads_refuse_a_user_without_the_role(
    client, session, signed_in_as, idp_licensed, path
):
    _user(session, "viewer@example.com", roles=[OTHER])
    response = client.get(
        path.replace("{id}", str(uuid.uuid4())),
        headers=signed_in_as("viewer@example.com"),
    )
    assert response.status_code == 403, response.text
    assert EDIT_ROLES in response.json()["detail"]


@pytest.mark.parametrize("path", IDP_READS)
def test_idp_reads_serve_a_user_with_the_role(
    client, session, signed_in_as, idp_licensed, path
):
    _user(session, "editor@example.com", roles=[EDIT_ROLES])
    provider = _provider(session)
    response = client.get(
        path.replace("{id}", str(provider.id)),
        headers=signed_in_as("editor@example.com"),
    )
    assert response.status_code == 200, response.text


def test_the_login_page_provider_list_stays_anonymous(client):
    """The login page lists SSO buttons through /api/auth/sso/providers,
    which needs no login and shows only id, name, type and start URL."""
    with patch("backend.api.sso_session._module_loaded", return_value=False):
        response = client.get("/api/auth/sso/providers")
    assert response.status_code == 200
    assert response.json() == []


def test_is_manage_tenants_ignores_case_and_spacing():
    assert manage_tenants_guard.is_manage_tenants(" manage   TENANTS ")
    assert not manage_tenants_guard.is_manage_tenants("Manage Tenant")
    assert not manage_tenants_guard.is_manage_tenants(None)
