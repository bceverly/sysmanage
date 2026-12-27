# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Unit tests for host management API endpoints.
Tests all host CRUD operations and registration endpoints.
"""

from backend.persistence import models
from backend.security import secret_digest


class TestHostDelete:
    """Test cases for DELETE /host/{host_id} endpoint."""

    def test_delete_host_success(self, client, session, auth_headers):
        """Test successful host deletion."""
        # Create a test host
        host = models.Host(
            fqdn="delete.example.com",
            ipv4="192.168.1.100",
            ipv6="2001:db8::1",
            active=True,
        )
        host.approval_status = "approved"
        session.add(host)
        session.commit()
        host_id = host.id

        response = client.delete(f"/api/v1/host/{host_id}", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["result"] is True

        # Verify host is deleted
        deleted_host = (
            session.query(models.Host).filter(models.Host.id == host_id).first()
        )
        assert deleted_host is None

    def test_delete_host_not_found(self, client, auth_headers):
        """Test deleting non-existent host."""
        response = client.delete("/api/v1/host/999", headers=auth_headers)

        assert response.status_code == 404
        data = response.json()
        assert "Host not found" in data["detail"]

    def test_delete_host_unauthorized(self, client):
        """Test deleting host without authentication."""
        response = client.delete("/api/v1/host/1")
        assert response.status_code == 401


class TestHostGet:
    """Test cases for GET /host/{host_id} endpoint."""

    def test_get_host_success(self, client, session, auth_headers):
        """Test getting host by ID."""
        # Create a test host
        host = models.Host(
            fqdn="get.example.com",
            ipv4="192.168.1.101",
            ipv6="2001:db8::2",
            active=True,
        )
        host.approval_status = "approved"
        session.add(host)
        session.commit()

        response = client.get(f"/api/v1/host/{host.id}", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["fqdn"] == "get.example.com"
        assert data["ipv4"] == "192.168.1.101"
        assert data["ipv6"] == "2001:db8::2"
        assert data["active"] is True

    def test_get_host_not_found(self, client, auth_headers):
        """Test getting non-existent host."""
        response = client.get("/api/v1/host/999", headers=auth_headers)

        assert response.status_code == 404
        data = response.json()
        assert "Host not found" in data["detail"]

    def test_get_host_unauthorized(self, client):
        """Test getting host without authentication."""
        response = client.get("/api/v1/host/1")
        assert response.status_code == 401


class TestHostsList:
    """Test cases for GET /hosts endpoint."""

    def test_get_hosts_success(self, client, session, auth_headers):
        """Test getting list of all hosts."""
        # Create multiple test hosts
        hosts = [
            models.Host(
                fqdn="host1.example.com",
                ipv4="192.168.1.10",
                ipv6="2001:db8::10",
                active=True,
            ),
            models.Host(
                fqdn="host2.example.com",
                ipv4="192.168.1.11",
                ipv6="2001:db8::11",
                active=False,
            ),
            models.Host(
                fqdn="host3.example.com",
                ipv4="192.168.1.12",
                ipv6="2001:db8::12",
                active=True,
            ),
        ]
        # Set approval status after creation
        hosts[0].approval_status = "approved"
        hosts[1].approval_status = "approved"
        hosts[2].approval_status = "pending"

        for host in hosts:
            session.add(host)
        session.commit()

        response = client.get("/api/v1/hosts", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 3

        # Verify host data - use exact matching for security
        fqdns = [host["fqdn"] for host in data]
        expected_fqdns = {"host1.example.com", "host2.example.com", "host3.example.com"}
        actual_fqdns = set(fqdns)
        assert expected_fqdns.issubset(actual_fqdns)

    def test_get_hosts_empty(self, client, auth_headers):
        """Test getting empty hosts list."""
        response = client.get("/api/v1/hosts", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 0

    def test_get_hosts_unauthorized(self, client):
        """Test getting hosts without authentication."""
        response = client.get("/api/v1/hosts")
        assert response.status_code == 401


class TestHostCreate:
    """Test cases for POST /host endpoint."""

    def test_create_host_success(self, client, session, auth_headers):
        """Test successful host creation."""
        host_data = {
            "fqdn": "newhost.example.com",
            "ipv4": "192.168.1.200",
            "ipv6": "2001:db8::200",
            "active": True,
        }

        response = client.post("/api/v1/host", json=host_data, headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["fqdn"] == "newhost.example.com"
        assert data["ipv4"] == "192.168.1.200"
        assert data["active"] is True

        # Verify host was created in database
        created_host = (
            session.query(models.Host)
            .filter(models.Host.fqdn == host_data["fqdn"])
            .first()
        )
        assert created_host is not None
        assert created_host.fqdn == host_data["fqdn"]
        assert created_host.ipv4 == host_data["ipv4"]
        assert created_host.ipv6 == host_data["ipv6"]
        assert created_host.active is True

    def test_create_host_duplicate_fqdn(self, client, session, auth_headers):
        """Test creating host with duplicate FQDN."""
        # Create existing host
        existing_host = models.Host(
            fqdn="duplicate.example.com",
            ipv4="192.168.1.100",
            ipv6="2001:db8::100",
            active=True,
        )
        existing_host.approval_status = "approved"
        session.add(existing_host)
        session.commit()

        # Try to create host with same FQDN
        host_data = {
            "fqdn": "duplicate.example.com",
            "ipv4": "192.168.1.101",
            "ipv6": "2001:db8::101",
            "active": True,
        }

        response = client.post("/api/v1/host", json=host_data, headers=auth_headers)

        assert response.status_code == 409
        data = response.json()
        assert "Host already exists" in data["detail"]

    def test_create_host_missing_fields(self, client, auth_headers):
        """Test creating host with missing required fields."""
        # Missing FQDN
        response = client.post(
            "/api/v1/host",
            json={"ipv4": "192.168.1.100", "ipv6": "2001:db8::100", "active": True},
            headers=auth_headers,
        )
        assert response.status_code == 422

        # Missing IPv4
        response = client.post(
            "/api/v1/host",
            json={"fqdn": "test.example.com", "ipv6": "2001:db8::100", "active": True},
            headers=auth_headers,
        )
        assert response.status_code == 422

    def test_create_host_unauthorized(self, client):
        """Test creating host without authentication."""
        host_data = {
            "fqdn": "test.example.com",
            "ipv4": "192.168.1.100",
            "ipv6": "2001:db8::100",
            "active": True,
        }
        response = client.post("/api/v1/host", json=host_data)
        assert response.status_code == 401


class TestHostUpdate:
    """Test cases for PUT /host/{host_id} endpoint."""

    def test_update_host_success(self, client, session, auth_headers):
        """Test successful host update."""
        # Create a test host
        host = models.Host(
            fqdn="update.example.com",
            ipv4="192.168.1.100",
            ipv6="2001:db8::100",
            active=False,
        )
        host.approval_status = "approved"
        session.add(host)
        session.commit()
        host_id = host.id

        # Update host
        update_data = {
            "fqdn": "updated.example.com",
            "ipv4": "192.168.1.200",
            "ipv6": "2001:db8::200",
            "active": True,
        }

        response = client.put(
            f"/api/v1/host/{host_id}", json=update_data, headers=auth_headers
        )

        assert response.status_code == 200
        data = response.json()
        assert data["fqdn"] == "updated.example.com"
        assert data["ipv4"] == "192.168.1.200"
        assert data["active"] is True

        # Verify updates in database
        session.refresh(host)
        assert host.fqdn == "updated.example.com"
        assert host.ipv4 == "192.168.1.200"
        assert host.ipv6 == "2001:db8::200"
        assert host.active is True

    def test_update_host_not_found(self, client, auth_headers):
        """Test updating non-existent host."""
        update_data = {
            "fqdn": "test.example.com",
            "ipv4": "192.168.1.100",
            "ipv6": "2001:db8::100",
            "active": True,
        }

        response = client.put(
            "/api/v1/host/999", json=update_data, headers=auth_headers
        )

        assert response.status_code == 404
        data = response.json()
        assert "Host not found" in data["detail"]

    def test_update_host_duplicate_fqdn(self, client, session, auth_headers):
        """Test updating host with duplicate FQDN."""
        # Create two hosts
        host1 = models.Host(
            fqdn="host1.example.com",
            ipv4="192.168.1.1",
            ipv6="2001:db8::1",
            active=True,
        )
        host1.approval_status = "approved"
        host2 = models.Host(
            fqdn="host2.example.com",
            ipv4="192.168.1.2",
            ipv6="2001:db8::2",
            active=True,
        )
        host2.approval_status = "approved"
        session.add_all([host1, host2])
        session.commit()

        # Try to update host2 with host1's FQDN
        update_data = {
            "fqdn": "host1.example.com",
            "ipv4": "192.168.1.100",
            "ipv6": "2001:db8::100",
            "active": True,
        }

        response = client.put(
            f"/api/v1/host/{host2.id}", json=update_data, headers=auth_headers
        )

        # API allows duplicate FQDNs on update
        assert response.status_code == 200
        data = response.json()
        assert data["fqdn"] == "host1.example.com"
        assert data["ipv4"] == "192.168.1.100"

    def test_update_host_unauthorized(self, client):
        """Test updating host without authentication."""
        update_data = {
            "fqdn": "test.example.com",
            "ipv4": "192.168.1.100",
            "ipv6": "2001:db8::100",
            "active": True,
        }
        response = client.put("/api/v1/host/1", json=update_data)
        assert response.status_code == 401


class TestHostRegister:
    """Test cases for POST /host/register endpoint (agent registration)."""

    def test_register_host_success_new(self, client, session):
        """Test successful new host registration."""
        registration_data = {
            "active": True,
            "fqdn": "agent.example.com",
            "hostname": "agent",
            "ipv4": "192.168.1.150",
            "ipv6": "2001:db8::150",
        }

        response = client.post("/api/host/register", json=registration_data)

        assert response.status_code == 200
        data = response.json()
        assert "id" in data
        assert data["fqdn"] == "agent.example.com"
        assert data["active"] is True

        # Verify host was created in database
        created_host = (
            session.query(models.Host)
            .filter(models.Host.fqdn == registration_data["fqdn"])
            .first()
        )
        assert created_host is not None
        assert created_host.fqdn == "agent.example.com"
        assert created_host.ipv4 == "192.168.1.150"
        # Phase 22.0: the credential is minted here and handed out exactly
        # once -- to the registration that created the host.
        # 28.5: the database keeps only the token's digest.
        assert created_host.host_token == secret_digest.digest(data["host_token"])
        assert data["host_token"] not in created_host.host_token

    def test_a_registration_retry_with_its_nonce_gets_its_credential(
        self, client, session
    ):
        """Phase 22: the reply to the registration that created the host was
        lost; the agent's retry presents the same nonce and gets the same id
        and a NEW token (28.5: the server keeps only a digest, and the agent
        has proven no token yet) -- anyone else naming the host still gets
        neither."""
        nonce = "n" * 48
        registration_data = {
            "active": True,
            "fqdn": "retry.example.com",
            "hostname": "retry",
            "ipv4": "192.168.1.160",
            "registration_nonce": nonce,
        }
        first = client.post("/api/host/register", json=registration_data).json()
        assert first["host_token"]

        retry = client.post("/api/host/register", json=registration_data).json()
        assert retry["id"] == first["id"]
        assert retry["host_token"] and retry["host_token"] != first["host_token"]
        session.expire_all()
        host = session.query(models.Host).filter(models.Host.id == first["id"]).one()
        assert host.host_token == secret_digest.digest(retry["host_token"])

        stranger = client.post(
            "/api/host/register",
            json={**registration_data, "registration_nonce": "x" * 48},
        ).json()
        assert "id" not in stranger and "host_token" not in stranger
        bare = client.post(
            "/api/host/register",
            json={
                k: v for k, v in registration_data.items() if k != "registration_nonce"
            },
        ).json()
        assert "id" not in bare and "host_token" not in bare

    def test_a_spent_nonce_recovers_nothing(self, client, session):
        """Once the agent proves its token the nonce is cleared: it can recover
        a credential that was never received, never one in use."""
        registration_data = {
            "active": True,
            "fqdn": "spent.example.com",
            "hostname": "spent",
            "ipv4": "192.168.1.161",
            "registration_nonce": "s" * 48,
        }
        client.post("/api/host/register", json=registration_data)
        host = (
            session.query(models.Host)
            .filter(models.Host.fqdn == "spent.example.com")
            .first()
        )
        assert host.registration_nonce_hash
        host.registration_nonce_hash = None  # what a verified handshake does
        session.commit()
        retry = client.post("/api/host/register", json=registration_data).json()
        assert "id" not in retry and "host_token" not in retry

    def test_a_rebuilt_host_takes_over_its_record_only_with_the_code(
        self, client, session
    ):
        """2026-11-24 (27.2): a rebuilt host's agent has no credential and is
        refused for good; an administrator's one-time code lets it take over
        the existing record with a NEW token.  Naming the host, a wrong code,
        a spent code or an expired one still get nothing."""
        from backend.security import (  # pylint: disable=import-outside-toplevel
            agent_reenroll,
        )

        reg = {"active": True, "fqdn": "rebuilt.example.com", "hostname": "rebuilt",
               "ipv4": "192.168.1.170", "registration_nonce": "o" * 48}  # fmt: skip
        first = client.post("/api/host/register", json=reg).json()
        host = session.query(models.Host).filter(models.Host.id == first["id"]).first()
        host.registration_nonce_hash = None  # the old agent proved its token
        host.certificate_serial = "old-serial"
        code, _expires = agent_reenroll.issue(host, "admin@example.com")
        session.commit()

        rebuilt = {k: v for k, v in reg.items() if k != "registration_nonce"}
        wrong = client.post(
            "/api/host/register", json={**rebuilt, "reenroll_code": "not-it"}
        ).json()
        assert "host_token" not in wrong

        taken = client.post(
            "/api/host/register", json={**rebuilt, "reenroll_code": code}
        ).json()
        assert taken["id"] == first["id"]
        assert taken["host_token"] and taken["host_token"] != first["host_token"]
        session.expire_all()
        host = session.query(models.Host).filter(models.Host.id == first["id"]).first()
        assert host.host_token == secret_digest.digest(taken["host_token"])
        assert host.reenroll_code_hash is None and host.certificate_serial is None

        again = client.post(
            "/api/host/register", json={**rebuilt, "reenroll_code": code}
        ).json()
        assert "host_token" not in again  # spent

        late, _expires = agent_reenroll.issue(host, "admin@example.com")
        host.reenroll_code_expires_at = (
            agent_reenroll._now() - agent_reenroll.CODE_TTL
        )  # pylint: disable=protected-access
        session.commit()
        expired = client.post(
            "/api/host/register", json={**rebuilt, "reenroll_code": late}
        ).json()
        assert "host_token" not in expired

    def test_admin_reenroll_needs_the_code(self, client, session, auth_headers):
        """28.4 (Bryan, 2026-12-18): "Re-enroll Agent" issues a one-time code.
        A registration naming the host without it gets no id and no token
        (it used to get the id), and the host is unchanged; with the code it
        gets a new token and the old one stops working."""
        reg = {"active": True, "fqdn": "lost.example.com", "hostname": "lost",
               "ipv4": "192.168.1.171", "registration_nonce": "l" * 48}  # fmt: skip
        first = client.post("/api/host/register", json=reg).json()
        host = session.query(models.Host).filter(models.Host.id == first["id"]).first()
        host.registration_nonce_hash = None
        host.approval_status = "approved"
        session.commit()
        issued = client.post(
            f"/api/v1/host/{first['id']}/reenroll", headers=auth_headers
        ).json()
        code = issued["reenroll_code"]

        claimant = {k: v for k, v in reg.items() if k != "registration_nonce"}
        refused = client.post("/api/host/register", json=claimant).json()
        assert "id" not in refused and "host_token" not in refused
        session.expire_all()
        host = session.query(models.Host).filter(models.Host.id == first["id"]).first()
        assert host.host_token == secret_digest.digest(first["host_token"])
        assert host.approval_status == "approved"

        taken = client.post(
            "/api/host/register", json={**claimant, "reenroll_code": code}
        ).json()
        assert taken["id"] == first["id"]
        assert taken["host_token"] != first["host_token"]

    def test_a_short_nonce_is_not_stored(self, client, session):
        client.post(
            "/api/host/register",
            json={"active": True, "fqdn": "short.example.com", "hostname": "short",
                  "registration_nonce": "abc"},  # fmt: skip
        )
        host = (
            session.query(models.Host)
            .filter(models.Host.fqdn == "short.example.com")
            .first()
        )
        assert host.registration_nonce_hash is None

    def test_register_host_success_existing(self, client, session):
        """A registration naming an existing host, without proof (28.4)."""
        # Create existing host
        existing_host = models.Host(
            fqdn="existing.example.com",
            ipv4="192.168.1.100",
            ipv6="2001:db8::100",
            active=True,
        )
        existing_host.approval_status = "approved"
        session.add(existing_host)
        session.commit()

        # Register same host with updated info
        registration_data = {
            "active": True,
            "fqdn": "existing.example.com",
            "hostname": "existing",
            "ipv4": "192.168.1.101",  # Updated IP
            "ipv6": "2001:db8::101",  # Updated IP
        }

        response = client.post("/api/host/register", json=registration_data)

        assert response.status_code == 200
        data = response.json()
        assert data["fqdn"] == "existing.example.com"
        # Phase 22.0: an existing host's id and token are never handed to
        # whoever names it.
        assert "id" not in data
        assert "host_token" not in data

        # 28.4: a name proves nothing, so the host is left as it was (its
        # agent's authenticated heartbeat keeps the addresses current).
        session.refresh(existing_host)
        assert existing_host.ipv4 == "192.168.1.100"
        assert existing_host.ipv6 == "2001:db8::100"

    def test_register_host_minimal_data(self, client, session):
        """Test host registration with minimal required data."""
        registration_data = {
            "active": True,
            "fqdn": "minimal.example.com",
            "hostname": "minimal",
        }

        response = client.post("/api/host/register", json=registration_data)

        assert response.status_code == 200
        data = response.json()
        assert data["fqdn"] == "minimal.example.com"
        assert data["active"] is True

        # Verify optional fields can be None
        created_host = (
            session.query(models.Host)
            .filter(models.Host.fqdn == registration_data["fqdn"])
            .first()
        )
        assert created_host is not None
        assert created_host.ipv4 is None
        assert created_host.fqdn == "minimal.example.com"

    def test_register_host_missing_required_fields(self, client):
        """Test host registration with missing required fields."""
        # Missing FQDN
        response = client.post(
            "/api/host/register", json={"active": True, "hostname": "test"}
        )
        assert response.status_code == 422

        # Missing hostname
        response = client.post(
            "/api/host/register", json={"active": True, "fqdn": "test.example.com"}
        )
        assert response.status_code == 422

        # Missing active flag
        response = client.post(
            "/api/host/register", json={"fqdn": "test.example.com", "hostname": "test"}
        )
        assert response.status_code == 422

    def test_register_host_invalid_data(self, client):
        """Test host registration with invalid data types."""
        # Invalid active field (should be boolean) - use a value that won't coerce
        response = client.post(
            "/api/host/register",
            json={
                "active": ["invalid"],  # Array won't coerce to boolean
                "fqdn": "test.example.com",
                "hostname": "test",
            },
        )
        assert response.status_code == 422

        # Empty FQDN - API accepts empty strings
        response = client.post(
            "/api/host/register", json={"active": True, "fqdn": "", "hostname": "test"}
        )
        assert response.status_code == 200


class TestHostCertificateRefusal:
    """Why a host's agent is refused, in the host API.  Hosts are served only
    under /api/v1 (the unversioned alias was retired)."""

    def _refused_host(self, session):
        # pylint: disable-next=import-outside-toplevel
        from datetime import datetime

        host = models.Host(fqdn="nextcloud.example.com", ipv4="192.0.2.7", active=True)
        host.approval_status = "approved"
        host.certificate_refused_reason = "wrong_host"
        host.certificate_refused_at = datetime(2026, 12, 27, 9, 30)
        session.add(host)
        session.commit()
        return host

    def test_the_host_page_says_why(self, client, session, auth_headers):
        host = self._refused_host(session)
        response = client.get(f"/api/v1/host/{host.id}", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()
        assert data["certificate_refused_reason"] == "wrong_host"
        assert data["certificate_refused_at"] == "2026-12-27T09:30:00+00:00"

    def test_the_hosts_list_says_why(self, client, session, auth_headers):
        self._refused_host(session)
        plain = models.Host(fqdn="ok.example.com", ipv4="192.0.2.8", active=True)
        plain.approval_status = "approved"
        session.add(plain)
        session.commit()
        response = client.get("/api/v1/hosts", headers=auth_headers)
        assert response.status_code == 200
        by_name = {row["fqdn"]: row for row in response.json()}
        assert (
            by_name["nextcloud.example.com"]["certificate_refused_reason"]
            == "wrong_host"
        )
        assert by_name["ok.example.com"]["certificate_refused_reason"] is None
        assert by_name["ok.example.com"]["certificate_refused_at"] is None

    def test_the_by_name_lookup_says_why(self, client, session, auth_headers):
        self._refused_host(session)
        response = client.get(
            "/api/v1/host/by_fqdn/nextcloud.example.com", headers=auth_headers
        )
        assert response.status_code == 200
        assert response.json()["certificate_refused_reason"] == "wrong_host"
