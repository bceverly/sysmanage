# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Tests for the Phase 8.1 access-groups + registration-keys API.

Exercises:
  - Auth gate on every endpoint.
  - Tree CRUD on AccessGroup including parent_id semantics.
  - Cycle prevention (self-parent, ancestor-loop).
  - Registration-key create returns the secret EXACTLY ONCE; subsequent
    list calls do not echo it.
  - Revoke is idempotent.

Phase 12.4: both routers are now gated behind the federation
controller engine.  An autouse fixture below stubs the license-service
+ module-loader checks so the existing access-groups CRUD tests still
exercise their happy paths without requiring an actual loaded engine.
The federation-gate behavior itself is covered separately by
``TestAccessGroupsFederationGate`` at the bottom of this file.
"""

# pylint: disable=missing-class-docstring,missing-function-docstring,redefined-outer-name

from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _grant_federation_engine(request):
    """Pretend the ``federation_controller_engine`` module is licensed
    AND loaded for every test in this file, except those in
    ``TestAccessGroupsFederationGate`` which want to verify the
    gate's deny path.

    Without this, every existing access-groups test would 403 at the
    router-level dependency before reaching its assertion.
    """
    if (
        request.cls is not None
        and request.cls.__name__ == "TestAccessGroupsFederationGate"
    ):
        yield
        return
    with patch("backend.licensing.feature_gate.license_service") as mock_license, patch(
        "backend.licensing.module_loader.module_loader"
    ) as mock_loader:
        mock_license.has_module.return_value = True
        mock_loader.is_module_loaded.return_value = True
        yield


class TestAccessGroupsAuth:
    def test_list_requires_auth(self, client):
        r = client.get("/api/v1/access-groups")
        assert r.status_code in [401, 403]

    def test_create_requires_auth(self, client):
        r = client.post("/api/v1/access-groups", json={"name": "no-auth"})
        assert r.status_code in [401, 403]


class TestAccessGroupsCrud:
    def test_create_root_group(self, client, auth_headers):
        r = client.post(
            "/api/v1/access-groups",
            json={"name": "DC-East", "description": "East-coast datacenter"},
            headers=auth_headers,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["name"] == "DC-East"
        assert body["parent_id"] is None
        assert "id" in body

    def test_list_after_create(self, client, auth_headers):
        client.post(
            "/api/v1/access-groups",
            json={"name": "DC-West"},
            headers=auth_headers,
        )
        r = client.get("/api/v1/access-groups", headers=auth_headers)
        assert r.status_code == 200
        names = [g["name"] for g in r.json()]
        assert "DC-West" in names

    def test_create_child_group(self, client, auth_headers):
        parent_resp = client.post(
            "/api/v1/access-groups",
            json={"name": "DC-Central"},
            headers=auth_headers,
        )
        parent_id = parent_resp.json()["id"]
        child_resp = client.post(
            "/api/v1/access-groups",
            json={"name": "DC-Central / Web", "parent_id": parent_id},
            headers=auth_headers,
        )
        assert child_resp.status_code == 200, child_resp.text
        assert child_resp.json()["parent_id"] == parent_id

    def test_create_with_unknown_parent_404(self, client, auth_headers):
        r = client.post(
            "/api/v1/access-groups",
            json={
                "name": "orphan",
                "parent_id": "00000000-0000-0000-0000-000000000099",
            },
            headers=auth_headers,
        )
        assert r.status_code == 404

    def test_get_one(self, client, auth_headers):
        created = client.post(
            "/api/v1/access-groups",
            json={"name": "single"},
            headers=auth_headers,
        ).json()
        r = client.get(f"/api/v1/access-groups/{created['id']}", headers=auth_headers)
        assert r.status_code == 200
        assert r.json()["id"] == created["id"]

    def test_update_name(self, client, auth_headers):
        created = client.post(
            "/api/v1/access-groups",
            json={"name": "rename-me"},
            headers=auth_headers,
        ).json()
        r = client.put(
            f"/api/v1/access-groups/{created['id']}",
            json={"name": "renamed"},
            headers=auth_headers,
        )
        assert r.status_code == 200
        assert r.json()["name"] == "renamed"

    def test_delete(self, client, auth_headers):
        created = client.post(
            "/api/v1/access-groups",
            json={"name": "ephemeral"},
            headers=auth_headers,
        ).json()
        r = client.delete(
            f"/api/v1/access-groups/{created['id']}", headers=auth_headers
        )
        assert r.status_code == 200


class TestAccessGroupsCycleGuard:
    def test_cannot_set_self_as_parent(self, client, auth_headers):
        created = client.post(
            "/api/v1/access-groups",
            json={"name": "loopy"},
            headers=auth_headers,
        ).json()
        r = client.put(
            f"/api/v1/access-groups/{created['id']}",
            json={"parent_id": created["id"]},
            headers=auth_headers,
        )
        assert r.status_code == 400

    def test_cannot_create_ancestor_cycle(self, client, auth_headers):
        """Build a chain a → b, then try to make a's parent be b → cycle."""
        a = client.post(
            "/api/v1/access-groups", json={"name": "a"}, headers=auth_headers
        ).json()
        b = client.post(
            "/api/v1/access-groups",
            json={"name": "b", "parent_id": a["id"]},
            headers=auth_headers,
        ).json()
        # Now try: a.parent = b would create the cycle a → b → a.
        r = client.put(
            f"/api/v1/access-groups/{a['id']}",
            json={"parent_id": b["id"]},
            headers=auth_headers,
        )
        assert r.status_code == 400


class TestRegistrationKeys:
    def test_create_returns_secret_exactly_once(self, client, auth_headers):
        """The plaintext key must be in the create response, but a
        subsequent list call must NOT echo it."""
        r = client.post(
            "/api/v1/registration-keys",
            json={"name": "first-key", "auto_approve": False},
            headers=auth_headers,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["key"], "create response must include the plaintext key"
        key_id = body["id"]
        secret = body["key"]

        list_resp = client.get("/api/v1/registration-keys", headers=auth_headers)
        assert list_resp.status_code == 200
        for entry in list_resp.json():
            if entry["id"] == key_id:
                # Either the field is absent or it's None -- never the secret.
                assert entry.get("key") in (
                    None,
                    "",
                ), "list endpoint leaked the plaintext registration key"
                break
        else:
            raise AssertionError("created key not found in list response")

        # Sanity: secret looks like a token, not blank or whitespace.
        assert len(secret) >= 32

    def test_revoke_is_idempotent(self, client, auth_headers):
        created = client.post(
            "/api/v1/registration-keys",
            json={"name": "revokable"},
            headers=auth_headers,
        ).json()
        r1 = client.post(
            f"/api/v1/registration-keys/{created['id']}/revoke", headers=auth_headers
        )
        r2 = client.post(
            f"/api/v1/registration-keys/{created['id']}/revoke", headers=auth_headers
        )
        assert r1.status_code == 200
        assert r2.status_code == 200

    def test_create_with_unknown_access_group_404(self, client, auth_headers):
        r = client.post(
            "/api/v1/registration-keys",
            json={
                "name": "bad-group",
                "access_group_id": "00000000-0000-0000-0000-000000000abc",
            },
            headers=auth_headers,
        )
        assert r.status_code == 404

    # ------------------------------------------------------------------
    # Phase 12.4: registration-key federation-site scoping
    # ------------------------------------------------------------------

    def test_create_with_unknown_site_id_returns_404(self, client, auth_headers):
        """Validation must reject a ``site_id`` that doesn't reference an
        existing FederationSite -- otherwise a typo or stale client
        cache would create an unusable key that silently rejects
        every enrolling agent."""
        r = client.post(
            "/api/v1/registration-keys",
            json={
                "name": "bad-site",
                "site_id": "00000000-0000-0000-0000-000000000def",
            },
            headers=auth_headers,
        )
        assert r.status_code == 404, r.text

    def test_create_without_site_id_keeps_field_null(self, client, auth_headers):
        """Default OSS / single-server keys have ``site_id=NULL`` so
        they're not federation-scoped -- pre-Phase-12.4 behavior."""
        r = client.post(
            "/api/v1/registration-keys",
            json={"name": "any-site"},
            headers=auth_headers,
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["site_id"] is None
        # ``list`` should also echo NULL.
        listing = client.get("/api/v1/registration-keys", headers=auth_headers).json()
        match = [entry for entry in listing if entry["id"] == body["id"]]
        assert match and match[0]["site_id"] is None

    def test_create_with_valid_site_id_persists(self, client, auth_headers, session):
        """When the site exists, the key persists its ``site_id`` and
        the response echoes it.

        Inserts the FederationSite directly via the SQLAlchemy session
        instead of going through the federation API (which the autouse
        fixture grants the engine for) -- fewer moving parts, just the
        registration-key path under test."""
        import uuid

        from backend.persistence.models import FederationSite  # noqa: PLC0415

        site_id = uuid.uuid4()
        session.add(
            FederationSite(
                id=site_id,
                name="cle-test",
                url="https://cle.example.com",
                status="enrolled",
                created_at=__import__("datetime").datetime.utcnow(),
                updated_at=__import__("datetime").datetime.utcnow(),
            )
        )
        session.commit()

        r = client.post(
            "/api/v1/registration-keys",
            json={"name": "scoped-key", "site_id": str(site_id)},
            headers=auth_headers,
        )
        assert r.status_code == 200, r.text
        assert r.json()["site_id"] == str(site_id)

    def test_create_with_removed_site_returns_404(self, client, auth_headers, session):
        """A removed site must not be a valid scope target -- its row
        is preserved for audit but can no longer accept enrollments."""
        import uuid

        from backend.persistence.models import FederationSite  # noqa: PLC0415

        site_id = uuid.uuid4()
        session.add(
            FederationSite(
                id=site_id,
                name="dead-site",
                url="https://dead.example.com",
                status="removed",
                created_at=__import__("datetime").datetime.utcnow(),
                updated_at=__import__("datetime").datetime.utcnow(),
            )
        )
        session.commit()

        r = client.post(
            "/api/v1/registration-keys",
            json={"name": "key-for-dead", "site_id": str(site_id)},
            headers=auth_headers,
        )
        assert r.status_code == 404, r.text

    def test_delete(self, client, auth_headers):
        created = client.post(
            "/api/v1/registration-keys",
            json={"name": "to-delete"},
            headers=auth_headers,
        ).json()
        r = client.delete(
            f"/api/v1/registration-keys/{created['id']}", headers=auth_headers
        )
        assert r.status_code == 200


class TestRegistrationKeyEnrollmentFlow:
    """End-to-end:  the agent's /host/register endpoint validates a
    registration_key against the RegistrationKey table, enrolls the
    new host into the matching access group, and applies auto_approve
    when the key allows it."""

    def test_register_without_key_works_pending(self, client, auth_headers):
        """Sanity:  no registration_key → host created with pending
        approval, same as before Phase 8.1."""
        r = client.post(
            "/api/host/register",
            json={
                "active": True,
                "fqdn": "no-key-host.example.com",
                "hostname": "no-key-host",
                "ipv4": "10.0.0.1",
            },
        )
        assert r.status_code == 200
        assert r.json()["approval_status"] == "pending"

    def test_register_with_invalid_key_403(self, client, auth_headers):
        r = client.post(
            "/api/host/register",
            json={
                "active": True,
                "fqdn": "bad-key.example.com",
                "hostname": "bad-key",
                "ipv4": "10.0.0.2",
                "registration_key": "definitely-not-a-real-key",
            },
        )
        assert r.status_code == 403

    def test_the_database_keeps_only_the_keys_digest(
        self, client, auth_headers, session
    ):
        """28.5: a copy of the database must not enroll machines.  The row
        holds sha256$<hex>; the plaintext still enrolls, the stored digest
        presented as a key does not."""
        from backend.persistence import models  # noqa: PLC0415
        from backend.security import secret_digest  # noqa: PLC0415

        body = client.post(
            "/api/v1/registration-keys",
            json={"name": "digest-key", "auto_approve": False},
            headers=auth_headers,
        ).json()
        session.expire_all()
        row = session.query(models.RegistrationKey).filter_by(id=body["id"]).one()
        assert row.key == secret_digest.digest(body["key"])
        assert body["key"] not in row.key

        refused = client.post(
            "/api/host/register",
            json={
                "active": True,
                "fqdn": "digest-as-key.example.com",
                "hostname": "digest-as-key",
                "ipv4": "10.0.0.9",
                "registration_key": row.key,
            },
        )
        assert refused.status_code == 403
        enrolled = client.post(
            "/api/host/register",
            json={
                "active": True,
                "fqdn": "plaintext-key.example.com",
                "hostname": "plaintext-key",
                "ipv4": "10.0.0.10",
                "registration_key": body["key"],
            },
        )
        assert enrolled.status_code == 200, enrolled.text

    def test_register_with_valid_auto_approve_key(self, client, auth_headers):
        """Create a registration key with auto_approve=True; verify a
        subsequent /host/register that presents that key creates an
        APPROVED host (not pending)."""
        key_resp = client.post(
            "/api/v1/registration-keys",
            json={"name": "auto-key", "auto_approve": True},
            headers=auth_headers,
        )
        assert key_resp.status_code == 200
        secret = key_resp.json()["key"]

        r = client.post(
            "/api/host/register",
            json={
                "active": True,
                "fqdn": "auto-approved-host.example.com",
                "hostname": "auto-approved-host",
                "ipv4": "10.0.0.3",
                "registration_key": secret,
            },
        )
        assert r.status_code == 200, r.text
        r.json()
        # The /host/register endpoint serializes the Host model, but the
        # exact key name varies by SQLAlchemy version (some include
        # ``approval_status``, others wrap fields).  Verify approval via
        # the list endpoint instead -- that's the API surface operators use.
        list_resp = client.get("/api/v1/hosts", headers=auth_headers)
        assert list_resp.status_code == 200
        matching = [
            h
            for h in list_resp.json()
            if h.get("fqdn") == "auto-approved-host.example.com"
        ]
        assert matching, "newly-registered host not in /api/v1/hosts"
        assert matching[0].get("approval_status") == "approved", (
            f"expected approved, got {matching[0].get('approval_status')!r}; "
            f"full row: {matching[0]}"
        )

    def test_register_with_valid_non_auto_approve_key(self, client, auth_headers):
        """auto_approve=False:  the key validates, the host enrolls into
        any associated access group, but stays PENDING."""
        key_resp = client.post(
            "/api/v1/registration-keys",
            json={"name": "manual-key", "auto_approve": False},
            headers=auth_headers,
        )
        secret = key_resp.json()["key"]
        r = client.post(
            "/api/host/register",
            json={
                "active": True,
                "fqdn": "manual-key-host.example.com",
                "hostname": "manual-key-host",
                "ipv4": "10.0.0.4",
                "registration_key": secret,
            },
        )
        assert r.status_code == 200
        # See note in the auto-approve test:  verify via the /api/v1/hosts
        # list endpoint, which reliably exposes approval_status.
        list_resp = client.get("/api/v1/hosts", headers=auth_headers)
        matching = [
            h
            for h in list_resp.json()
            if h.get("fqdn") == "manual-key-host.example.com"
        ]
        assert matching
        assert matching[0].get("approval_status") == "pending"


class TestRegistrationKeyModel:
    """Unit tests for RegistrationKey.is_usable() -- the gate the
    registration handler will use to accept/reject incoming agents."""

    def test_revoked_key_not_usable(self):
        from backend.persistence.models import RegistrationKey  # noqa: WPS433

        key = RegistrationKey(name="x", revoked=True, max_uses=None)
        assert key.is_usable() is False

    def test_expired_key_not_usable(self):
        from datetime import datetime, timedelta, timezone

        from backend.persistence.models import RegistrationKey  # noqa: WPS433

        key = RegistrationKey(
            name="x",
            revoked=False,
            expires_at=datetime.now(timezone.utc).replace(tzinfo=None)
            - timedelta(seconds=1),
        )
        assert key.is_usable() is False

    def test_max_uses_exceeded_not_usable(self):
        from backend.persistence.models import RegistrationKey  # noqa: WPS433

        key = RegistrationKey(name="x", revoked=False, max_uses=3, use_count=3)
        assert key.is_usable() is False

    def test_unrestricted_key_is_usable(self):
        from backend.persistence.models import RegistrationKey  # noqa: WPS433

        key = RegistrationKey(name="x", revoked=False, max_uses=None, use_count=0)
        assert key.is_usable() is True


# ---------------------------------------------------------------------------
# Phase 12.4: federation controller engine gate
# ---------------------------------------------------------------------------


class TestAccessGroupsFederationGate:
    """Verify that both routers (``/api/v1/access-groups`` and
    ``/api/v1/registration-keys``) return 402 (license missing) or 503
    (license OK but engine not loaded) when the federation controller
    engine isn't available.

    The autouse fixture at the top of this file is skipped for this
    class so the real ``license_service`` / ``module_loader`` calls
    fire -- we patch them explicitly per test for the specific failure
    mode we want to assert.
    """

    def test_groups_list_returns_402_when_license_missing(self, client, auth_headers):
        with patch("backend.licensing.feature_gate.license_service") as mock_license:
            mock_license.has_module.return_value = False
            r = client.get("/api/v1/access-groups", headers=auth_headers)
        assert r.status_code == 402
        body = r.json()
        assert body["detail"]["error"] == "pro_plus_required"
        assert body["detail"]["module"] == "federation_controller_engine"

    def test_groups_list_returns_503_when_license_ok_but_unloaded(
        self, client, auth_headers
    ):
        with patch(
            "backend.licensing.feature_gate.license_service"
        ) as mock_license, patch(
            "backend.licensing.module_loader.module_loader"
        ) as mock_loader:
            mock_license.has_module.return_value = True
            mock_loader.is_module_loaded.return_value = False
            r = client.get("/api/v1/access-groups", headers=auth_headers)
        assert r.status_code == 503
        body = r.json()
        assert body["detail"]["error"] == "module_not_available"
        assert body["detail"]["module"] == "federation_controller_engine"

    def test_registration_keys_list_is_gated_too(self, client, auth_headers):
        """The second router (``/api/v1/registration-keys``) wears the
        same gate.  A separate test pin so a future refactor that
        drops the gate on one router but not the other gets caught."""
        with patch("backend.licensing.feature_gate.license_service") as mock_license:
            mock_license.has_module.return_value = False
            r = client.get("/api/v1/registration-keys", headers=auth_headers)
        assert r.status_code == 402
        body = r.json()
        assert body["detail"]["module"] == "federation_controller_engine"

    def test_groups_create_is_gated(self, client, auth_headers):
        """Write-side endpoints share the router-level dependency, so
        gating one read endpoint implicitly gates them all -- but pin
        a write to defend against future per-handler override drift."""
        with patch("backend.licensing.feature_gate.license_service") as mock_license:
            mock_license.has_module.return_value = False
            r = client.post(
                "/api/v1/access-groups",
                json={"name": "blocked-by-gate"},
                headers=auth_headers,
            )
        assert r.status_code == 402
