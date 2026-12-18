# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Unit tests for Ubuntu Pro settings API endpoints.
Tests the /api/v1/ubuntu-pro/ endpoints with various scenarios.
"""

from datetime import datetime, timezone
from unittest.mock import Mock, patch

from backend.persistence import models


class TestUbuntuProSettingsGet:
    """Test cases for the GET /api/v1/ubuntu-pro/ endpoint."""

    def test_get_settings_success_existing(self, client, session, auth_headers):
        """Test successful retrieval of existing Ubuntu Pro settings."""
        # Create existing settings
        now = datetime.now(timezone.utc)
        settings = models.UbuntuProSettings(
            master_key="C1234567890123456789012345",
            organization_name="Test Organization",
            auto_attach_enabled=True,
            created_at=now,
            updated_at=now,
        )
        session.add(settings)
        session.commit()

        # Test get settings
        response = client.get("/api/v1/ubuntu-pro/", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert "id" in data and len(data["id"]) > 0
        assert data["master_key"] is None  # never sent back (28.5)
        assert data["has_master_key"] is True
        assert data["organization_name"] == "Test Organization"
        assert data["auto_attach_enabled"] is True
        assert "created_at" in data
        assert "updated_at" in data

    def test_get_settings_creates_default_if_not_exists(
        self, client, session, auth_headers
    ):
        """Test that default settings are created if they don't exist."""
        # Ensure no settings exist
        assert session.query(models.UbuntuProSettings).count() == 0

        # Test get settings
        response = client.get("/api/v1/ubuntu-pro/", headers=auth_headers)

        assert response.status_code == 200
        data = response.json()
        assert "id" in data and len(data["id"]) > 0
        assert data["master_key"] is None
        assert data["organization_name"] is None
        assert data["auto_attach_enabled"] is False

        # Verify settings were created in database
        assert session.query(models.UbuntuProSettings).count() == 1

    def test_get_settings_unauthorized(self, client, session):
        """Test that unauthorized requests are rejected."""
        response = client.get("/api/v1/ubuntu-pro/")
        assert response.status_code == 401

    def test_get_settings_creates_default_with_proper_timestamps(
        self, client, session, auth_headers
    ):
        """Test that default settings are created with proper timestamps when none exist."""
        response = client.get("/api/v1/ubuntu-pro/", headers=auth_headers)
        assert response.status_code == 200
        data = response.json()

        # Verify the default settings structure
        assert "id" in data and len(data["id"]) > 0
        assert data["master_key"] is None
        assert data["organization_name"] is None
        assert data["auto_attach_enabled"] is False
        assert "created_at" in data
        assert "updated_at" in data

        # Verify timestamps are present and properly formatted
        from datetime import datetime

        created_at = datetime.fromisoformat(data["created_at"].replace("Z", "+00:00"))
        updated_at = datetime.fromisoformat(data["updated_at"].replace("Z", "+00:00"))
        assert created_at is not None
        assert updated_at is not None


class TestUbuntuProSettingsUpdate:
    """Test cases for the PUT /api/v1/ubuntu-pro/ endpoint."""

    def test_update_settings_success_existing(self, client, session, auth_headers):
        """Test successful update of existing Ubuntu Pro settings."""
        # Create existing settings
        now = datetime.now(timezone.utc)
        settings = models.UbuntuProSettings(
            master_key="C1111111111111111111111111",
            organization_name="Old Organization",
            auto_attach_enabled=False,
            created_at=now,
            updated_at=now,
        )
        session.add(settings)
        session.commit()

        # Test update
        update_data = {
            "master_key": "C2222222222222222222222222",
            "organization_name": "New Organization",
            "auto_attach_enabled": True,
        }

        response = client.put(
            "/api/v1/ubuntu-pro/", headers=auth_headers, json=update_data
        )

        assert response.status_code == 200
        data = response.json()
        assert "id" in data and len(data["id"]) > 0
        assert data["master_key"] is None  # never sent back (28.5)
        assert data["has_master_key"] is True
        assert data["organization_name"] == "New Organization"
        assert data["auto_attach_enabled"] is True

        # Verify database was updated
        updated_settings = session.query(models.UbuntuProSettings).first()
        assert updated_settings.master_key == "C2222222222222222222222222"
        assert updated_settings.organization_name == "New Organization"
        assert updated_settings.auto_attach_enabled is True

    def test_update_settings_creates_new_if_not_exists(
        self, client, session, auth_headers
    ):
        """Test that new settings are created if they don't exist."""
        # Ensure no settings exist
        assert session.query(models.UbuntuProSettings).count() == 0

        # Test update
        update_data = {
            "master_key": "C3333333333333333333333333",
            "organization_name": "New Organization",
            "auto_attach_enabled": True,
        }

        response = client.put(
            "/api/v1/ubuntu-pro/", headers=auth_headers, json=update_data
        )

        assert response.status_code == 200
        data = response.json()
        assert "id" in data and len(data["id"]) > 0
        assert data["master_key"] is None  # never sent back (28.5)
        assert data["has_master_key"] is True
        assert data["organization_name"] == "New Organization"
        assert data["auto_attach_enabled"] is True

        # Verify settings were created in database
        assert session.query(models.UbuntuProSettings).count() == 1

    def test_update_settings_partial_update(self, client, session, auth_headers):
        """Test partial update of settings."""
        # Create existing settings
        now = datetime.now(timezone.utc)
        settings = models.UbuntuProSettings(
            master_key="C1111111111111111111111111",
            organization_name="Test Organization",
            auto_attach_enabled=False,
            created_at=now,
            updated_at=now,
        )
        session.add(settings)
        session.commit()

        # Test partial update (only master key)
        update_data = {"master_key": "C4444444444444444444444444"}

        response = client.put(
            "/api/v1/ubuntu-pro/", headers=auth_headers, json=update_data
        )

        assert response.status_code == 200
        data = response.json()
        assert data["master_key"] is None  # never sent back (28.5)
        assert data["has_master_key"] is True
        assert data["organization_name"] == "Test Organization"  # Unchanged
        assert data["auto_attach_enabled"] is False  # Unchanged

    def test_update_settings_clear_master_key(self, client, session, auth_headers):
        """Test clearing the master key by setting it to empty string."""
        # Create existing settings with master key
        now = datetime.now(timezone.utc)
        settings = models.UbuntuProSettings(
            master_key="C1111111111111111111111111",
            organization_name="Test Organization",
            auto_attach_enabled=True,
            created_at=now,
            updated_at=now,
        )
        session.add(settings)
        session.commit()

        # Test clearing master key
        update_data = {"master_key": ""}

        response = client.put(
            "/api/v1/ubuntu-pro/", headers=auth_headers, json=update_data
        )

        assert response.status_code == 200
        data = response.json()
        assert data["master_key"] is None

    def test_update_settings_invalid_master_key(self, client, session, auth_headers):
        """Test validation of invalid master keys."""
        # Test key that doesn't start with 'C'
        update_data = {"master_key": "INVALID123456789012345"}

        response = client.put(
            "/api/v1/ubuntu-pro/", headers=auth_headers, json=update_data
        )
        assert response.status_code == 422
        # FastAPI validation errors have a different structure
        error_detail = response.json()
        assert "detail" in error_detail

        # Test key that's too short
        update_data = {"master_key": "C123"}

        response = client.put(
            "/api/v1/ubuntu-pro/", headers=auth_headers, json=update_data
        )
        assert response.status_code == 422
        error_detail = response.json()
        assert "detail" in error_detail

    def test_update_settings_invalid_organization_name(
        self, client, session, auth_headers
    ):
        """Test validation of organization name length."""
        update_data = {"organization_name": "x" * 256}  # Too long

        response = client.put(
            "/api/v1/ubuntu-pro/", headers=auth_headers, json=update_data
        )
        assert response.status_code == 422
        error_detail = response.json()
        assert "detail" in error_detail

    def test_update_settings_empty_organization_name(
        self, client, session, auth_headers
    ):
        """Test that empty organization name gets converted to None."""
        update_data = {"organization_name": "   "}  # Empty string with spaces

        response = client.put(
            "/api/v1/ubuntu-pro/", headers=auth_headers, json=update_data
        )

        assert response.status_code == 200
        data = response.json()
        assert data["organization_name"] is None  # Should be converted to None

        # Verify in database
        settings = session.query(models.UbuntuProSettings).first()
        assert settings.organization_name is None

    def test_update_settings_unauthorized(self, client, session):
        """Test that unauthorized requests are rejected."""
        update_data = {"master_key": "C1234567890123456789012345"}

        response = client.put("/api/v1/ubuntu-pro/", json=update_data)
        assert response.status_code == 401


class TestUbuntuProSettingsClearKey:
    """Test cases for the DELETE /api/v1/ubuntu-pro/master-key endpoint."""

    def test_clear_master_key_success(self, client, session, auth_headers):
        """Test successful clearing of master key."""
        # Create settings with master key
        now = datetime.now(timezone.utc)
        settings = models.UbuntuProSettings(
            master_key="C1234567890123456789012345",
            organization_name="Test Organization",
            auto_attach_enabled=True,
            created_at=now,
            updated_at=now,
        )
        session.add(settings)
        session.commit()

        # Test clear master key
        response = client.delete("/api/v1/ubuntu-pro/master-key", headers=auth_headers)

        assert response.status_code == 200
        assert "Master key cleared successfully" in response.json()["message"]

        # Verify key was cleared in database
        updated_settings = session.query(models.UbuntuProSettings).first()
        assert updated_settings.master_key is None
        assert updated_settings.organization_name == "Test Organization"  # Unchanged

    def test_clear_master_key_no_settings(self, client, session, auth_headers):
        """Test clearing master key when no settings exist."""
        # Ensure no settings exist
        assert session.query(models.UbuntuProSettings).count() == 0

        # Test clear master key
        response = client.delete("/api/v1/ubuntu-pro/master-key", headers=auth_headers)

        assert response.status_code == 200
        assert "No settings found to clear" in response.json()["message"]

    def test_clear_master_key_unauthorized(self, client, session):
        """Test that unauthorized requests are rejected."""
        response = client.delete("/api/v1/ubuntu-pro/master-key")
        assert response.status_code == 401


class TestUbuntuProSettingsKeyStatus:
    """Test cases for the GET /api/v1/ubuntu-pro/master-key/status endpoint."""

    def test_get_key_status_with_key(self, client, session, auth_headers):
        """Test getting key status when master key exists."""
        # Create settings with master key
        now = datetime.now(timezone.utc)
        settings = models.UbuntuProSettings(
            master_key="C1234567890123456789012345",
            organization_name="Test Organization",
            auto_attach_enabled=True,
            created_at=now,
            updated_at=now,
        )
        session.add(settings)
        session.commit()

        # Test get key status
        response = client.get(
            "/api/v1/ubuntu-pro/master-key/status", headers=auth_headers
        )

        assert response.status_code == 200
        data = response.json()
        assert data["has_master_key"] is True
        assert data["organization_name"] == "Test Organization"
        assert data["auto_attach_enabled"] is True

    def test_get_key_status_without_key(self, client, session, auth_headers):
        """Test getting key status when no master key exists."""
        # Create settings without master key
        now = datetime.now(timezone.utc)
        settings = models.UbuntuProSettings(
            master_key=None,
            organization_name=None,
            auto_attach_enabled=False,
            created_at=now,
            updated_at=now,
        )
        session.add(settings)
        session.commit()

        # Test get key status
        response = client.get(
            "/api/v1/ubuntu-pro/master-key/status", headers=auth_headers
        )

        assert response.status_code == 200
        data = response.json()
        assert data["has_master_key"] is False
        assert data["organization_name"] is None
        assert data["auto_attach_enabled"] is False

    def test_get_key_status_no_settings(self, client, session, auth_headers):
        """Test getting key status when no settings exist."""
        # Ensure no settings exist
        assert session.query(models.UbuntuProSettings).count() == 0

        # Test get key status
        response = client.get(
            "/api/v1/ubuntu-pro/master-key/status", headers=auth_headers
        )

        assert response.status_code == 200
        data = response.json()
        assert data["has_master_key"] is False
        assert data["organization_name"] is None
        assert data["auto_attach_enabled"] is False


class TestUbuntuProEnrollment:
    """Test cases for the POST /api/v1/ubuntu-pro/enroll endpoint."""

    def test_enroll_with_master_key_success(self, client, session, auth_headers):
        """Test successful enrollment using master key."""
        # Create Ubuntu Pro settings with master key
        now = datetime.now(timezone.utc)
        settings = models.UbuntuProSettings(
            master_key="C1234567890123456789012345",
            organization_name="Test Organization",
            auto_attach_enabled=True,
            created_at=now,
            updated_at=now,
        )
        session.add(settings)

        # Create test hosts
        host1 = models.Host(active=True, fqdn="test1.example.com", status="up")
        host2 = models.Host(active=True, fqdn="test2.example.com", status="up")
        session.add(host1)
        session.add(host2)
        session.commit()
        session.refresh(host1)
        session.refresh(host2)

        # Mock queue operations
        with patch(
            "backend.api.ubuntu_pro_settings.queue_ops.enqueue_message"
        ) as mock_enqueue, patch(
            "backend.websocket.messages.create_command_message"
        ) as mock_create_cmd:
            mock_enqueue.return_value = (
                "550e8400-e29b-41d4-a716-446655440000"  # Return a message_id
            )
            mock_create_cmd.return_value = {"command": "ubuntu_pro_attach", "data": {}}

            # Test enrollment
            enrollment_data = {
                "host_ids": [str(host1.id), str(host2.id)],
                "use_master_key": True,
            }

            response = client.post(
                "/api/v1/ubuntu-pro/enroll", headers=auth_headers, json=enrollment_data
            )

            assert response.status_code == 200
            data = response.json()
            assert "results" in data
            assert len(data["results"]) == 2

            # Check results
            for result in data["results"]:
                assert result["success"] is True
                assert "Ubuntu Pro enrollment initiated" in result["message"]
                assert result["hostname"] in ["test1.example.com", "test2.example.com"]

            # Verify enqueue_message was called for both hosts
            assert mock_enqueue.call_count == 2

        # 28.2: enroll is audited once, without the key.
        # (the request itself is also recorded by the audit trail middleware)
        audits = (
            session.query(models.AuditLog)
            .filter(models.AuditLog.entity_type != "api_request")
            .all()
        )
        assert len(audits) == 1
        assert "C1234567890123456789012345" not in str(audits[0].details)

    def test_enroll_with_custom_key_success(self, client, session, auth_headers):
        """Test successful enrollment using custom key."""
        # Create test host
        host = models.Host(active=True, fqdn="test.example.com", status="up")
        session.add(host)
        session.commit()
        session.refresh(host)

        # Mock queue operations
        with patch(
            "backend.api.ubuntu_pro_settings.queue_ops.enqueue_message"
        ) as mock_enqueue, patch(
            "backend.websocket.messages.create_command_message"
        ) as mock_create_cmd:
            mock_enqueue.return_value = (
                "550e8400-e29b-41d4-a716-446655440000"  # Return a message_id
            )
            mock_create_cmd.return_value = {"command": "ubuntu_pro_attach", "data": {}}

            # Test enrollment with custom key
            enrollment_data = {
                "host_ids": [str(host.id)],
                "use_master_key": False,
                "custom_key": "C9876543210987654321098765",
            }

            response = client.post(
                "/api/v1/ubuntu-pro/enroll", headers=auth_headers, json=enrollment_data
            )

            assert response.status_code == 200
            data = response.json()
            assert data["results"][0]["success"] is True
            mock_enqueue.assert_called_once()

    def test_enroll_no_master_key_configured(self, client, session, auth_headers):
        """Test enrollment failure when no master key is configured."""
        # Create test host
        host = models.Host(active=True, fqdn="test.example.com", status="up")
        session.add(host)
        session.commit()
        session.refresh(host)

        # Test enrollment without master key configured
        enrollment_data = {
            "host_ids": [str(host.id)],
            "use_master_key": True,
        }

        response = client.post(
            "/api/v1/ubuntu-pro/enroll", headers=auth_headers, json=enrollment_data
        )

        assert response.status_code == 400
        assert "No master key configured" in response.json()["detail"]

    def test_enroll_refuses_a_user_without_attach(self, client, session, auth_headers):
        """ROADMAP 28.1: any login could attach every listed host."""
        from backend.auth.auth_bearer import require_authenticated_user
        from backend.main import app

        app.dependency_overrides[require_authenticated_user] = lambda: Mock(
            has_role=lambda _role: False
        )
        try:
            with patch(
                "backend.api.ubuntu_pro_settings.QueueOperations.enqueue_message"
            ) as enqueue:
                response = client.post(
                    "/api/v1/ubuntu-pro/enroll",
                    headers=auth_headers,
                    json={
                        "host_ids": ["550e8400-e29b-41d4-a716-446655440009"],
                        "use_master_key": False,
                        "custom_key": "C1234567890123456789012345",
                    },
                )
        finally:
            app.dependency_overrides.pop(require_authenticated_user, None)
        assert response.status_code == 403
        assert "ATTACH_UBUNTU_PRO" in response.json()["detail"]
        enqueue.assert_not_called()

    def test_enroll_invalid_custom_key(self, client, session, auth_headers):
        """Test enrollment with invalid custom key."""
        # Test with key that doesn't start with 'C'
        enrollment_data = {
            "host_ids": ["550e8400-e29b-41d4-a716-446655440001"],
            "use_master_key": False,
            "custom_key": "INVALID123",
        }

        response = client.post(
            "/api/v1/ubuntu-pro/enroll", headers=auth_headers, json=enrollment_data
        )

        assert response.status_code == 422  # Validation error

    def test_enroll_missing_custom_key(self, client, session, auth_headers):
        """Test enrollment without custom key when not using master key."""
        enrollment_data = {
            "host_ids": ["550e8400-e29b-41d4-a716-446655440002"],
            "use_master_key": False,
            # Missing custom_key
        }

        response = client.post(
            "/api/v1/ubuntu-pro/enroll", headers=auth_headers, json=enrollment_data
        )

        assert response.status_code == 422  # Validation error

    def test_enroll_nonexistent_host(self, client, session, auth_headers):
        """Test enrollment with non-existent host."""
        # Create Ubuntu Pro settings
        now = datetime.now(timezone.utc)
        settings = models.UbuntuProSettings(
            master_key="C1234567890123456789012345",
            organization_name="Test Organization",
            auto_attach_enabled=True,
            created_at=now,
            updated_at=now,
        )
        session.add(settings)
        session.commit()

        # Test enrollment with non-existent host
        enrollment_data = {
            "host_ids": [
                "550e8400-e29b-41d4-a716-446655440999"
            ],  # Non-existent host ID
            "use_master_key": True,
        }

        response = client.post(
            "/api/v1/ubuntu-pro/enroll", headers=auth_headers, json=enrollment_data
        )

        assert response.status_code == 200
        data = response.json()
        assert data["results"][0]["success"] is False
        assert "Host not found or inactive" in data["results"][0]["error"]

    def test_enroll_websocket_error(self, client, session, auth_headers):
        """Test enrollment when message queueing fails."""
        # Create Ubuntu Pro settings and host
        now = datetime.now(timezone.utc)
        settings = models.UbuntuProSettings(
            master_key="C1234567890123456789012345",
            organization_name="Test Organization",
            auto_attach_enabled=True,
            created_at=now,
            updated_at=now,
        )
        host = models.Host(active=True, fqdn="test.example.com", status="up")
        session.add(settings)
        session.add(host)
        session.commit()
        session.refresh(host)

        # Mock queue operation failure
        with patch(
            "backend.api.ubuntu_pro_settings.queue_ops.enqueue_message"
        ) as mock_enqueue, patch(
            "backend.websocket.messages.create_command_message"
        ) as mock_create_cmd:
            mock_enqueue.side_effect = RuntimeError("Queue operation failed")
            mock_create_cmd.return_value = {"command": "ubuntu_pro_attach", "data": {}}

            # Test enrollment
            enrollment_data = {
                "host_ids": [str(host.id)],
                "use_master_key": True,
            }

            response = client.post(
                "/api/v1/ubuntu-pro/enroll", headers=auth_headers, json=enrollment_data
            )

            assert response.status_code == 200
            data = response.json()
            assert data["results"][0]["success"] is False
            assert "Failed to send enrollment command" in data["results"][0]["error"]

    def test_enroll_empty_host_ids(self, client, session, auth_headers):
        """Test enrollment with empty host_ids list."""
        enrollment_data = {
            "host_ids": [],  # Empty list
            "use_master_key": True,
        }

        response = client.post(
            "/api/v1/ubuntu-pro/enroll", headers=auth_headers, json=enrollment_data
        )

        assert response.status_code == 422  # Validation error

    def test_enroll_unauthorized(self, client, session):
        """Test that unauthorized requests are rejected."""
        enrollment_data = {
            "host_ids": ["550e8400-e29b-41d4-a716-446655440003"],
            "use_master_key": True,
        }

        response = client.post("/api/v1/ubuntu-pro/enroll", json=enrollment_data)
        assert response.status_code == 401
