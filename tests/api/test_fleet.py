# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Unit tests for fleet management API endpoints.
Tests fleet status, agent management, and command sending endpoints.
"""

from unittest.mock import Mock, patch


def _seed_hosts(session, *fqdns):
    """The status routes list only the active tenant's hosts."""
    import uuid

    from backend.persistence.models import Host

    for fqdn in fqdns:
        session.add(
            Host(
                id=uuid.uuid4(),
                fqdn=fqdn,
                active=True,
                platform="Linux",
                approval_status="approved",
            )
        )
    session.commit()


def _details(entry):
    """An audit row's details: the test mirror stores them as JSON text."""
    import json

    return (
        entry.details if isinstance(entry.details, dict) else json.loads(entry.details)
    )


class TestFleetStatus:
    """Test cases for GET /fleet/status endpoint."""

    @patch("backend.api.fleet.connection_manager")
    def test_get_fleet_status_success(
        self, mock_connection_manager, client, auth_headers, session
    ):
        """Test getting fleet status with connected agents."""
        _seed_hosts(session, "agent1.example.com", "agent2.example.com")
        # Mock active agents
        mock_agents = [
            {
                "hostname": "agent1.example.com",
                "platform": "Linux",
                "last_seen": "2023-01-01T12:00:00Z",
                "status": "connected",
            },
            {
                "hostname": "agent2.example.com",
                "platform": "Windows",
                "last_seen": "2023-01-01T12:01:00Z",
                "status": "connected",
            },
        ]
        mock_connection_manager.get_active_agents.return_value = mock_agents

        response = client.get("/api/v1/fleet/status", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["total_agents"] == 2
        assert len(data["agents"]) == 2
        assert data["agents"][0]["hostname"] == "agent1.example.com"
        assert data["agents"][1]["hostname"] == "agent2.example.com"

    @patch("backend.api.fleet.connection_manager")
    def test_get_fleet_status_empty(
        self, mock_connection_manager, client, auth_headers
    ):
        """Test getting fleet status with no connected agents."""
        mock_connection_manager.get_active_agents.return_value = []

        response = client.get("/api/v1/fleet/status", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data["total_agents"] == 0
        assert data["agents"] == []

    def test_get_fleet_status_unauthorized(self, client):
        """Test getting fleet status without authentication."""
        response = client.get("/api/v1/fleet/status")
        assert response.status_code == 401


class TestListAgents:
    """Test cases for GET /fleet/agents endpoint."""

    @patch("backend.api.fleet.connection_manager")
    def test_list_agents_success(
        self, mock_connection_manager, client, auth_headers, session
    ):
        """Test listing all connected agents."""
        _seed_hosts(session, "agent1.example.com")
        mock_agents = [
            {
                "id": "agent1",
                "hostname": "agent1.example.com",
                "platform": "Linux",
                "last_seen": "2023-01-01T12:00:00Z",
            }
        ]
        mock_connection_manager.get_active_agents.return_value = mock_agents

        response = client.get("/api/v1/fleet/agents", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert len(data) == 1
        assert data[0]["hostname"] == "agent1.example.com"

    @patch("backend.api.fleet.connection_manager")
    def test_list_agents_empty(self, mock_connection_manager, client, auth_headers):
        """Test listing agents when none are connected."""
        mock_connection_manager.get_active_agents.return_value = []

        response = client.get("/api/v1/fleet/agents", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert data == []

    def test_list_agents_unauthorized(self, client):
        """Test listing agents without authentication."""
        response = client.get("/api/v1/fleet/agents")
        assert response.status_code == 401


class TestGetAgent:
    """Test cases for GET /fleet/agent/{hostname} endpoint."""

    @patch("backend.api.fleet.connection_manager")
    def test_get_agent_success(
        self, mock_connection_manager, client, auth_headers, session
    ):
        """Test getting specific agent by hostname."""
        _seed_hosts(session, "test.example.com")
        mock_agent = {
            "id": "agent1",
            "hostname": "test.example.com",
            "platform": "Linux",
            "last_seen": "2023-01-01T12:00:00Z",
        }
        mock_connection_manager.get_agent_by_hostname.return_value = mock_agent

        response = client.get(
            "/api/v1/fleet/agent/test.example.com", headers=auth_headers
        )

        assert response.status_code == 200
        data = response.json()
        assert data["hostname"] == "test.example.com"
        assert data["platform"] == "Linux"

        # Verify connection manager was called correctly
        mock_connection_manager.get_agent_by_hostname.assert_called_once_with(
            "test.example.com"
        )

    @patch("backend.api.fleet.connection_manager")
    def test_get_agent_not_found(self, mock_connection_manager, client, auth_headers):
        """Test getting non-existent agent."""
        mock_connection_manager.get_agent_by_hostname.return_value = None

        response = client.get(
            "/api/v1/fleet/agent/nonexistent.example.com", headers=auth_headers
        )

        assert response.status_code == 404
        data = response.json()
        assert "not found" in data["detail"]

    def test_get_agent_unauthorized(self, client):
        """Test getting agent without authentication."""
        response = client.get("/api/v1/fleet/agent/test.example.com")
        assert response.status_code == 401


class TestSendCommand:
    """Test cases for POST /fleet/agent/{hostname}/command endpoint."""

    @patch("backend.api.fleet.queue_ops")
    def test_send_command_success(self, mock_queue_ops, client, auth_headers, session):
        """Test successfully sending command to agent."""
        import uuid

        from backend.persistence.models import Host

        # Create host in database
        host = Host(
            id=uuid.uuid4(),
            fqdn="test.example.com",
            active=True,
            platform="Linux",
        )
        session.add(host)
        session.commit()

        # Mock queue operations
        mock_queue_ops.enqueue_message = Mock()

        command_data = {
            "command_type": "get_system_info",
            "parameters": {},
            "timeout": 300,
        }

        response = client.post(
            "/api/v1/fleet/agent/test.example.com/command",
            json=command_data,
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "sent"
        assert "command_id" in data
        # Use exact matching for security - check specific message format
        assert data["message"] == "Command get_system_info sent to test.example.com"

        # Verify enqueue_message was called
        mock_queue_ops.enqueue_message.assert_called_once()

    def test_send_command_host_not_found(self, client, auth_headers):
        """Test sending command to non-existent host."""
        command_data = {
            "command_type": "get_system_info",
            "parameters": {},
            "timeout": 300,
        }

        response = client.post(
            "/api/v1/fleet/agent/offline.example.com/command",
            json=command_data,
            headers=auth_headers,
        )

        assert response.status_code == 404
        data = response.json()
        assert "Host not found" in data["detail"]

    def test_send_command_invalid_type(self, client, auth_headers):
        """Test sending command with invalid command type."""
        command_data = {
            "command_type": "invalid_command",
            "parameters": {},
            "timeout": 300,
        }

        response = client.post(
            "/api/v1/fleet/agent/test.example.com/command",
            json=command_data,
            headers=auth_headers,
        )

        assert response.status_code == 422  # Validation error

    def test_send_command_missing_fields(self, client, auth_headers):
        """Test sending command with missing required fields."""
        # Missing command_type
        response = client.post(
            "/api/v1/fleet/agent/test.example.com/command",
            json={"parameters": {}},
            headers=auth_headers,
        )
        assert response.status_code == 422

    def test_send_command_unauthorized(self, client):
        """Test sending command without authentication."""
        command_data = {
            "command_type": "get_system_info",
            "parameters": {},
            "timeout": 300,
        }

        response = client.post(
            "/api/v1/fleet/agent/test.example.com/command", json=command_data
        )
        assert response.status_code == 401


class TestShellCommand:
    """Test cases for POST /fleet/agent/{hostname}/shell endpoint."""

    @patch("backend.api.fleet.queue_ops")
    def test_send_shell_command_success(
        self, mock_queue_ops, client, auth_headers, session
    ):
        """Test successfully sending shell command to agent."""
        import uuid

        from backend.persistence.models import Host

        # Create host in database
        host = Host(
            id=uuid.uuid4(),
            fqdn="test.example.com",
            active=True,
            platform="Linux",
        )
        session.add(host)
        session.commit()

        # Mock queue operations
        mock_queue_ops.enqueue_message = Mock()

        shell_data = {"command": "ls -la", "timeout": 60, "working_directory": "/tmp"}

        response = client.post(
            "/api/v1/fleet/agent/test.example.com/shell",
            json=shell_data,
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "sent"
        assert data["command"] == "ls -la"
        # Use exact matching for security - check specific message format
        assert data["message"] == "Shell command sent to test.example.com"

        # Verify enqueue_message was called
        mock_queue_ops.enqueue_message.assert_called_once()

    def test_send_shell_command_host_not_found(self, client, auth_headers):
        """Test sending shell command to non-existent host."""
        shell_data = {"command": "ls -la", "timeout": 60}

        response = client.post(
            "/api/v1/fleet/agent/nonexistent.example.com/shell",
            json=shell_data,
            headers=auth_headers,
        )

        assert response.status_code == 404
        data = response.json()
        assert "Host not found" in data["detail"]

    def test_send_shell_command_missing_command(self, client, auth_headers):
        """Test sending shell command without command field."""
        response = client.post(
            "/api/v1/fleet/agent/test.example.com/shell",
            json={"timeout": 60},
            headers=auth_headers,
        )
        assert response.status_code == 422

    def test_send_shell_command_unauthorized(self, client):
        """Test sending shell command without authentication."""
        shell_data = {"command": "ls -la", "timeout": 60}

        response = client.post(
            "/api/v1/fleet/agent/test.example.com/shell", json=shell_data
        )
        assert response.status_code == 401


class TestPackageManagement:
    """Test cases for package management endpoints."""

    @patch("backend.api.fleet.queue_ops")
    def test_install_package_success(
        self, mock_queue_ops, client, auth_headers, session
    ):
        """Test successfully sending package install command."""
        import uuid

        from backend.persistence.models import Host

        # Create host in database
        host = Host(
            id=uuid.uuid4(),
            fqdn="test.example.com",
            active=True,
            platform="Linux",
        )
        session.add(host)
        session.commit()

        # Mock queue operations
        mock_queue_ops.enqueue_message = Mock()

        package_data = {"package_name": "nginx", "version": "1.18.0", "timeout": 600}

        response = client.post(
            "/api/v1/fleet/agent/test.example.com/install-package",
            json=package_data,
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "sent"
        assert data["package"] == "nginx"
        # Use exact matching for security - check specific message format
        assert (
            data["message"] == "Package installation command sent to test.example.com"
        )

        # Verify enqueue_message was called
        mock_queue_ops.enqueue_message.assert_called_once()

        # 28.2: the install is audited (it wrote no entry before).
        from backend.persistence.models import AuditLog

        entries = session.query(AuditLog).all()
        assert len(entries) == 1
        assert entries[0].action_type == "EXECUTE"
        assert entries[0].entity_id == str(host.id)
        assert _details(entries[0])["package_name"] == "nginx"

    def test_install_package_missing_name(self, client, auth_headers):
        """Test installing package without package name."""
        response = client.post(
            "/api/v1/fleet/agent/test.example.com/install-package",
            json={"version": "1.0.0"},
            headers=auth_headers,
        )
        assert response.status_code == 422


class TestServiceManagement:
    """Test cases for service management endpoints."""

    @patch("backend.api.fleet.queue_ops")
    def test_restart_service_success(
        self, mock_queue_ops, client, auth_headers, session
    ):
        """Test successfully sending service restart command."""
        import uuid

        from backend.persistence.models import Host

        # Create host in database
        host = Host(
            id=uuid.uuid4(),
            fqdn="test.example.com",
            active=True,
            platform="Linux",
        )
        session.add(host)
        session.commit()

        # Mock queue operations
        mock_queue_ops.enqueue_message = Mock()

        service_data = {"service_name": "apache2", "timeout": 120}

        response = client.post(
            "/api/v1/fleet/agent/test.example.com/restart-service",
            json=service_data,
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "sent"
        # Use exact matching for security - check specific message format
        assert data["message"] == "Service restart command sent to test.example.com"

        # Verify enqueue_message was called
        mock_queue_ops.enqueue_message.assert_called_once()

    def test_restart_service_missing_name(self, client, auth_headers):
        """Test restarting service without service name."""
        response = client.post(
            "/api/v1/fleet/agent/test.example.com/restart-service",
            json={"timeout": 120},
            headers=auth_headers,
        )
        assert response.status_code == 422


class TestSystemCommands:
    """Test cases for system-level commands."""

    @patch("backend.api.fleet.queue_ops")
    def test_update_system_success(self, mock_queue_ops, client, auth_headers, session):
        """Test successfully sending system update command."""
        import uuid

        from backend.persistence.models import Host

        # Create host in database
        host = Host(
            id=uuid.uuid4(),
            fqdn="test.example.com",
            active=True,
            platform="Linux",
        )
        session.add(host)
        session.commit()

        # Mock queue operations
        mock_queue_ops.enqueue_message = Mock()

        response = client.post(
            "/api/v1/fleet/agent/test.example.com/update-system",
            json={},
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "sent"
        # Use exact matching for security - check specific message format
        assert data["message"] == "System update command sent to test.example.com"

        # Verify enqueue_message was called
        mock_queue_ops.enqueue_message.assert_called_once()

    @patch("backend.api.fleet.queue_ops")
    def test_reboot_system_success(self, mock_queue_ops, client, auth_headers, session):
        """Test successfully sending system reboot command."""
        import uuid

        from backend.persistence.models import Host

        # Create host in database
        host = Host(
            id=uuid.uuid4(),
            fqdn="test.example.com",
            active=True,
            platform="Linux",
        )
        session.add(host)
        session.commit()

        # Mock queue operations
        mock_queue_ops.enqueue_message = Mock()

        response = client.post(
            "/api/v1/fleet/agent/test.example.com/reboot", json={}, headers=auth_headers
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "sent"
        # Use exact matching for security - check specific message format
        assert data["message"] == "Reboot command sent to test.example.com"

        # Verify enqueue_message was called
        mock_queue_ops.enqueue_message.assert_called_once()


class TestBroadcastCommand:
    """Test cases for broadcast commands."""

    @patch("backend.api.fleet.queue_ops")
    def test_broadcast_command_success(
        self, mock_queue_ops, client, auth_headers, session
    ):
        """Broadcast enqueues one OUTBOUND row per active host (no direct
        websocket fan-out); ``sent_to`` is the count of rows enqueued."""
        import uuid

        from backend.persistence.models import Host

        # Three active, approved hosts → expect three enqueues.
        for fqdn in ("a.example.com", "b.example.com", "c.example.com"):
            session.add(
                Host(
                    id=uuid.uuid4(),
                    fqdn=fqdn,
                    active=True,
                    platform="Linux",
                    approval_status="approved",
                )
            )
        session.commit()

        mock_queue_ops.enqueue_message = Mock()

        broadcast_data = {
            "command_type": "get_system_info",
            "parameters": {},
            "timeout": 300,
        }

        response = client.post(
            "/api/v1/fleet/broadcast/command", json=broadcast_data, headers=auth_headers
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "broadcast"
        assert data["sent_to"] == 3
        assert "broadcast to 3 agents" in data["message"]
        assert mock_queue_ops.enqueue_message.call_count == 3

        # 28.2: an unheld fan-out is audited once (it wrote no entry before).
        from backend.persistence.models import AuditLog

        entries = session.query(AuditLog).all()
        assert len(entries) == 1
        assert _details(entries[0])["command_type"] == "get_system_info"
        assert _details(entries[0])["sent_to"] == 3

    def test_broadcast_command_missing_message(self, client, auth_headers):
        """Test broadcasting without message."""
        response = client.post(
            "/api/v1/fleet/broadcast/command",
            json={"message_type": "NOTIFICATION"},
            headers=auth_headers,
        )
        assert response.status_code == 422

    def test_broadcast_command_unauthorized(self, client):
        """Test broadcasting without authentication."""
        broadcast_data = {"message": "Test message", "message_type": "NOTIFICATION"}

        response = client.post("/api/v1/fleet/broadcast/command", json=broadcast_data)
        assert response.status_code == 401


class TestFleetRolesAndTenancy:
    """28.1/28.5: the command routes checked no role and the status routes
    listed every connected agent, whichever tenant it belonged to."""

    @staticmethod
    def _no_roles():
        from backend.auth.auth_bearer import require_authenticated_user
        from backend.main import app

        app.dependency_overrides[require_authenticated_user] = lambda: Mock(
            has_role=lambda _role: False
        )
        return require_authenticated_user

    @patch("backend.api.fleet.queue_ops")
    def test_command_routes_refuse_a_user_without_the_role(
        self, mock_queue_ops, client, auth_headers, session
    ):
        from backend.main import app

        _seed_hosts(session, "test.example.com")
        dep = self._no_roles()
        try:
            calls = [
                (
                    "/api/v1/fleet/agent/test.example.com/command",
                    {"command_type": "get_system_info", "parameters": {}},
                ),
                ("/api/v1/fleet/agent/test.example.com/shell", {"command": "id"}),
                (
                    "/api/v1/fleet/agent/test.example.com/install-package",
                    {"package_name": "vim"},
                ),
                (
                    "/api/v1/fleet/agent/test.example.com/restart-service",
                    {"service_name": "sshd"},
                ),
                ("/api/v1/fleet/agent/test.example.com/update-system", None),
                ("/api/v1/fleet/agent/test.example.com/reboot", None),
                (
                    "/api/v1/fleet/broadcast/command",
                    {"command_type": "get_system_info", "parameters": {}},
                ),
                ("/api/v1/fleet/broadcast/shell", {"command": "id"}),
                (
                    "/api/v1/fleet/platform/Linux/command",
                    {"command_type": "get_system_info", "parameters": {}},
                ),
            ]
            for url, body in calls:
                response = client.post(url, json=body, headers=auth_headers)
                assert response.status_code == 403, url
            mock_queue_ops.enqueue_message.assert_not_called()
        finally:
            app.dependency_overrides.pop(dep, None)

    @patch("backend.api.fleet.connection_manager")
    def test_status_hides_agents_that_are_not_this_tenants_hosts(
        self, mock_connection_manager, client, auth_headers, session
    ):
        _seed_hosts(session, "mine.example.com")
        mock_connection_manager.get_active_agents.return_value = [
            {"agent_id": "a", "hostname": "mine.example.com"},
            {"agent_id": "b", "hostname": "other-tenant.example.com"},
        ]
        mock_connection_manager.get_agent_by_hostname.return_value = {
            "agent_id": "b",
            "hostname": "other-tenant.example.com",
        }

        status = client.get("/api/v1/fleet/status", headers=auth_headers).json()
        assert [a["hostname"] for a in status["agents"]] == ["mine.example.com"]
        listed = client.get("/api/v1/fleet/agents", headers=auth_headers).json()
        assert [a["hostname"] for a in listed] == ["mine.example.com"]
        response = client.get(
            "/api/v1/fleet/agent/other-tenant.example.com", headers=auth_headers
        )
        assert response.status_code == 404


@patch("backend.api.fleet.queue_ops")
def test_broadcast_message_names_the_command_not_its_enum(
    mock_queue_ops, client, auth_headers, session
):
    """The answer said "Command CommandType.GET_SYSTEM_INFO broadcast to 3
    agents" (str() of the enum; lab 2026-12-22): it names the command."""
    _seed_hosts(session, "a.example.com", "b.example.com")
    mock_queue_ops.enqueue_message = Mock()
    body = {"command_type": "get_system_info", "parameters": {}}
    data = client.post(
        "/api/v1/fleet/broadcast/command", json=body, headers=auth_headers
    ).json()
    assert data["message"] == "Command get_system_info broadcast to 2 agents"
    data = client.post(
        "/api/v1/fleet/platform/Linux/command", json=body, headers=auth_headers
    ).json()
    assert data["message"] == "Command get_system_info sent to 2 Linux agents"


@patch("backend.api.fleet.queue_ops")
def test_broadcast_reports_hosts_not_yet_approved_apart(
    mock_queue_ops, client, auth_headers, session
):
    """A host still waiting for approval is queued too (it gets the command
    once approved) but is not counted in ``sent_to`` (lab 2026-12-22: the
    answer said 3 for 2 hosts that got it)."""
    import uuid

    from backend.persistence.models import AuditLog, Host

    _seed_hosts(session, "a.example.com", "b.example.com")
    session.add(
        Host(
            id=uuid.uuid4(),
            fqdn="new.example.com",
            active=True,
            platform="Linux",
            approval_status="pending",
        )
    )
    session.commit()
    mock_queue_ops.enqueue_message = Mock()
    body = {"command_type": "get_system_info", "parameters": {}}
    data = client.post(
        "/api/v1/fleet/broadcast/command", json=body, headers=auth_headers
    ).json()
    assert data["sent_to"] == 2
    assert data["awaiting_host_approval"] == 1
    assert data["message"] == (
        "Command get_system_info broadcast to 2 agents. Hosts that get the "
        "command once they are approved (not approved yet): 1"
    )
    assert mock_queue_ops.enqueue_message.call_count == 3
    entry = (
        session.query(AuditLog)
        .filter(AuditLog.description == "Sent command get_system_info to 2 hosts")
        .one()
    )
    assert _details(entry)["awaiting_host_approval"] == 1

    mock_queue_ops.enqueue_message.reset_mock()
    shell = {"command": "uptime"}
    data = client.post(
        "/api/v1/fleet/broadcast/shell", json=shell, headers=auth_headers
    ).json()
    assert (data["sent_to"], data["awaiting_host_approval"]) == (2, 1)


@patch("backend.api.fleet.queue_ops")
def test_broadcast_with_every_host_approved_adds_no_waiting_text(
    mock_queue_ops, client, auth_headers, session
):
    _seed_hosts(session, "a.example.com")
    mock_queue_ops.enqueue_message = Mock()
    body = {"command_type": "get_system_info", "parameters": {}}
    data = client.post(
        "/api/v1/fleet/broadcast/command", json=body, headers=auth_headers
    ).json()
    assert data["awaiting_host_approval"] == 0
    assert data["message"] == "Command get_system_info broadcast to 1 agents"
