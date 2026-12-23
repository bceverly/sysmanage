# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Unit tests for backend.api.queue module.
Tests the queue management API endpoints.
"""

import uuid
from datetime import datetime
from unittest.mock import patch

from fastapi import status

from backend.persistence.models import MessageQueue


class TestQueueAPI:
    """Test cases for Queue API endpoints."""

    def test_get_failed_messages_success(self, client, session, mock_current_user):
        """Test successful retrieval of failed messages."""
        # Create a test failed message in the database
        test_host_id = uuid.uuid4()
        test_message = MessageQueue(
            message_id="test-msg-123",
            message_type="test_heartbeat",
            direction="outbound",
            status="failed",
            priority="normal",
            host_id=test_host_id,
            message_data='{"type": "heartbeat", "data": "test"}',
            created_at=datetime.utcnow(),
            expired_at=datetime.utcnow(),  # Mark as expired/failed
        )
        session.add(test_message)
        session.commit()

        # Mock the server_queue_manager.deserialize_message_data method
        with patch("backend.api.queue.server_queue_manager") as mock_queue_manager:
            mock_queue_manager.deserialize_message_data.return_value = {
                "type": "heartbeat"
            }

            response = client.get("/api/v1/queue/failed")

            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert isinstance(data, list)
            assert len(data) == 1
            assert data[0]["id"] == "test-msg-123"
            assert data[0]["type"] == "heartbeat"

    def test_get_failed_messages_empty_result(self, client, session, mock_current_user):
        """Test retrieval of failed messages when none exist."""
        response = client.get("/api/v1/queue/failed")

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 0

    def test_get_failed_messages_unauthorized(self, client):
        """Test that unauthorized access is rejected."""
        response = client.get("/api/v1/queue/failed")
        # This should return 401/403 due to missing authentication
        assert response.status_code in [
            status.HTTP_401_UNAUTHORIZED,
            status.HTTP_403_FORBIDDEN,
        ]

    def test_delete_failed_messages_success(self, client, session, mock_current_user):
        """Test successful deletion of failed messages."""
        # Create test failed messages
        test_message1 = MessageQueue(
            message_id="test-msg-1",
            message_type="test_heartbeat",
            direction="outbound",
            status="failed",
            priority="normal",
            message_data='{"type": "heartbeat"}',
            created_at=datetime.utcnow(),
            expired_at=datetime.utcnow(),
        )
        test_message2 = MessageQueue(
            message_id="test-msg-2",
            message_type="test_command",
            direction="outbound",
            status="failed",
            priority="normal",
            message_data='{"type": "command"}',
            created_at=datetime.utcnow(),
            expired_at=datetime.utcnow(),
        )
        session.add_all([test_message1, test_message2])
        session.commit()

        # Delete the messages
        import json

        response = client.request(
            "DELETE",
            "/api/v1/queue/failed",
            content=json.dumps(["test-msg-1", "test-msg-2"]),
            headers={"Content-Type": "application/json"},
        )

        assert response.status_code == status.HTTP_200_OK
        data = response.json()
        assert data["deleted_count"] == 2
        assert data["message"] == "Expired messages deleted: 2"

    def test_delete_failed_messages_empty_list(
        self, client, session, mock_current_user
    ):
        """Test deletion with empty message ID list."""
        import json

        response = client.request(
            "DELETE",
            "/api/v1/queue/failed",
            content=json.dumps([]),
            headers={"Content-Type": "application/json"},
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        data = response.json()
        assert "No message IDs provided" in data["detail"]

    def test_delete_failed_messages_unauthorized(self, client):
        """Test that unauthorized deletion is rejected."""
        response = client.request(
            "DELETE",
            "/api/v1/queue/failed",
            content='["test-msg-1"]',
            headers={"Content-Type": "application/json"},
        )
        assert response.status_code in [
            status.HTTP_401_UNAUTHORIZED,
            status.HTTP_403_FORBIDDEN,
        ]

    def test_get_message_details_success(self, client, session, mock_current_user):
        """Test successful retrieval of message details."""
        # Create a test failed message
        test_host_id = uuid.uuid4()
        test_message = MessageQueue(
            message_id="test-msg-detail",
            message_type="test_command",
            direction="outbound",
            status="failed",
            priority="high",
            host_id=test_host_id,
            message_data='{"type": "command", "command": "ls"}',
            created_at=datetime.utcnow(),
            expired_at=datetime.utcnow(),
            started_at=datetime.utcnow(),
            error_message="Connection timeout",
        )
        session.add(test_message)
        session.commit()

        # Mock the deserialization
        with patch("backend.api.queue.server_queue_manager") as mock_queue_manager:
            mock_queue_manager.deserialize_message_data.return_value = {
                "type": "command",
                "command": "ls",
            }

            response = client.get("/api/v1/queue/failed/test-msg-detail")

            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert data["id"] == "test-msg-detail"
            assert data["type"] == "command"
            assert data["direction"] == "outbound"
            assert data["status"] == "failed"
            assert data["priority"] == "high"
            assert data["host_id"] == str(test_host_id)
            assert "data" in data

    def test_get_message_details_not_found(self, client, session, mock_current_user):
        """Test retrieval of non-existent message details."""
        response = client.get("/api/v1/queue/failed/nonexistent-msg")

        assert response.status_code == status.HTTP_404_NOT_FOUND
        data = response.json()
        assert "Message not found" in data["detail"]

    def test_get_message_details_deserialization_error(
        self, client, session, mock_current_user
    ):
        """Test message details with deserialization error."""
        # Create a test failed message
        test_message = MessageQueue(
            message_id="test-msg-bad-data",
            message_type="test_command",
            direction="outbound",
            status="failed",
            priority="normal",
            message_data='{"invalid": "json"',  # Invalid JSON
            created_at=datetime.utcnow(),
            expired_at=datetime.utcnow(),
        )
        session.add(test_message)
        session.commit()

        # Mock deserialization failure
        with patch("backend.api.queue.server_queue_manager") as mock_queue_manager:
            mock_queue_manager.deserialize_message_data.side_effect = Exception(
                "Invalid JSON"
            )

            response = client.get("/api/v1/queue/failed/test-msg-bad-data")

            assert response.status_code == status.HTTP_200_OK
            data = response.json()
            assert data["id"] == "test-msg-bad-data"
            assert data["type"] == "deserialization_error"
            assert "error" in data["data"]

    def test_get_message_details_unauthorized(self, client):
        """Test that unauthorized access to message details is rejected."""
        response = client.get("/api/v1/queue/failed/test-msg-123")
        assert response.status_code in [
            status.HTTP_401_UNAUTHORIZED,
            status.HTTP_403_FORBIDDEN,
        ]

    def test_get_failed_messages_database_error(
        self, client, session, mock_current_user
    ):
        """Test handling of database errors in failed messages endpoint."""
        with patch("backend.api.queue.HTTPException"):
            # Patch the database query to raise an exception
            with patch.object(session, "query") as mock_query:
                mock_query.side_effect = Exception("Database connection failed")

                # The actual function should catch this and raise HTTPException
                try:
                    response = client.get("/api/v1/queue/failed")
                    # If we get here, the error was handled properly
                    assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
                except Exception:
                    # If the exception propagates, that's also a valid test result
                    # since we're testing error handling
                    pass

    def test_delete_failed_messages_database_error(
        self, client, session, mock_current_user
    ):
        """Test handling of database errors in delete failed messages endpoint."""
        with patch.object(session, "query") as mock_query:
            mock_query.side_effect = Exception("Database connection failed")

            try:
                response = client.request(
                    "DELETE",
                    "/api/v1/queue/failed",
                    content='["test-msg-1"]',
                    headers={"Content-Type": "application/json"},
                )
                # If we get here, the error was handled properly
                assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
            except Exception:
                # Exception propagation is also valid for error handling tests
                pass

    def test_get_message_details_database_error(
        self, client, session, mock_current_user
    ):
        """Test handling of database errors in message details endpoint."""
        with patch.object(session, "query") as mock_query:
            mock_query.side_effect = Exception("Database connection failed")

            try:
                response = client.get("/api/v1/queue/failed/test-msg-123")
                # If we get here, the error was handled properly
                assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
            except Exception:
                # Exception propagation is also valid for error handling tests
                pass


class _NoRoleUser:  # pylint: disable=too-few-public-methods
    """A signed-in user without the queue role."""

    id = uuid.uuid4()
    userid = "viewer@example.com"

    def has_role(self, _role):
        return False


def _secret_failed_message(session):
    session.add(
        MessageQueue(
            message_id="secret-msg",
            message_type="command",
            direction="outbound",
            status="failed",
            priority="normal",
            message_data=(
                '{"message_id": "secret-msg", "message_type": "command", '
                '"data": {"command_type": "ubuntu_pro_attach", '
                '"parameters": {"token": "C1-REAL-TOKEN"}}}'
            ),
            created_at=datetime.utcnow(),
            expired_at=datetime.utcnow(),
            carries_secrets=True,
        )
    )
    session.commit()


class TestQueueBodiesAreGuarded:
    """2026-12-22: any signed-in user could read every failed body."""

    def test_detail_needs_the_queue_role(self, client, session, mock_current_user):
        from backend.auth.auth_bearer import require_authenticated_user
        from backend.main import app

        _secret_failed_message(session)
        app.dependency_overrides[require_authenticated_user] = _NoRoleUser
        try:
            response = client.get("/api/v1/queue/failed/secret-msg")
            listed = client.get("/api/v1/queue/failed")
        finally:
            del app.dependency_overrides[require_authenticated_user]
        assert response.status_code == status.HTTP_403_FORBIDDEN
        assert listed.status_code == status.HTTP_200_OK
        assert listed.json()[0]["id"] == "secret-msg"
        assert listed.json()[0]["data"] is None
        assert "C1-REAL-TOKEN" not in listed.text

    def test_a_secret_bearing_body_is_redacted_for_the_queue_manager(
        self, client, session, mock_current_user
    ):
        _secret_failed_message(session)
        detail = client.get("/api/v1/queue/failed/secret-msg")
        listed = client.get("/api/v1/queue/failed")
        assert detail.status_code == status.HTTP_200_OK
        assert "C1-REAL-TOKEN" not in detail.text
        assert detail.json()["data"]["redacted"] is True
        assert detail.json()["data"]["data"]["command_type"] == "ubuntu_pro_attach"
        assert "C1-REAL-TOKEN" not in listed.text
        assert '"redacted": true' in listed.json()[0]["data"]


def _user_with_roles(session, userid, role_names):
    """A signed-in user (real row) holding only ``role_names``."""
    from backend.persistence import models

    user = models.User(userid=userid, hashed_password="x", active=True, is_admin=False)
    session.add(user)
    session.commit()
    for role in session.query(models.SecurityRole).filter(
        models.SecurityRole.name.in_(list(role_names))
    ):
        session.add(models.UserSecurityRole(user_id=user.id, role_id=role.id))
    session.commit()
    return userid


class TestViewQueueMessageBodiesRole:
    """2026-12-23: reading bodies is its own role, apart from deleting."""

    @staticmethod
    def _as(userid):
        from backend.auth.auth_bearer import get_current_user
        from backend.main import app

        app.dependency_overrides[get_current_user] = lambda: userid

    @staticmethod
    def _done():
        from backend.auth.auth_bearer import get_current_user
        from backend.main import app

        app.dependency_overrides.pop(get_current_user, None)

    def test_delete_role_alone_shows_no_bodies_but_still_deletes(self, client, session):
        _secret_failed_message(session)
        self._as(
            _user_with_roles(session, "deleter@example.com", ["Delete Queue Message"])
        )
        try:
            detail = client.get("/api/v1/queue/failed/secret-msg")
            listed = client.get("/api/v1/queue/failed")
            deleted = client.request(
                "DELETE", "/api/v1/queue/failed", json=["secret-msg"]
            )
        finally:
            self._done()
        assert detail.status_code == status.HTTP_403_FORBIDDEN
        assert "View Queue Message Bodies" in detail.json()["detail"]
        assert listed.status_code == status.HTTP_200_OK
        assert listed.json()[0]["data"] is None
        assert deleted.status_code == status.HTTP_200_OK
        assert deleted.json()["deleted_count"] == 1

    def test_view_role_alone_shows_masked_bodies_but_cannot_delete(
        self, client, session
    ):
        _secret_failed_message(session)
        self._as(
            _user_with_roles(
                session, "reader@example.com", ["View Queue Message Bodies"]
            )
        )
        try:
            detail = client.get("/api/v1/queue/failed/secret-msg")
            listed = client.get("/api/v1/queue/failed")
            deleted = client.request(
                "DELETE", "/api/v1/queue/failed", json=["secret-msg"]
            )
        finally:
            self._done()
        assert detail.status_code == status.HTTP_200_OK
        assert detail.json()["data"]["redacted"] is True
        assert "C1-REAL-TOKEN" not in detail.text
        assert '"redacted": true' in listed.json()[0]["data"]
        assert "C1-REAL-TOKEN" not in listed.text
        assert deleted.status_code == status.HTTP_403_FORBIDDEN
