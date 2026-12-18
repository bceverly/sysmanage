# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Tests for the message handlers module.

This module tests the main message handler functions that route
messages from agents to appropriate handlers.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.api.message_handlers import (
    handle_command_acknowledgment,
    handle_command_result,
    handle_config_acknowledgment,
    handle_diagnostic_result,
)


class TestHandleCommandResult:
    """Test cases for handle_command_result function."""

    @pytest.mark.asyncio
    async def test_routes_script_execution_result(self, mock_connection):
        """Test that script execution results are routed correctly."""
        message_data = {
            "execution_id": "exec-123",
            "result": {"status": "completed"},
        }

        with patch(
            "backend.api.handlers.handle_script_execution_result",
            new_callable=AsyncMock,
        ) as mock_handler:
            with patch("backend.persistence.db.get_db") as mock_get_db:
                mock_session = MagicMock()
                mock_get_db.return_value = iter([mock_session])
                mock_handler.return_value = {"status": "processed"}

                await handle_command_result(mock_session, mock_connection, message_data)

                mock_handler.assert_called_once()

    @pytest.mark.asyncio
    async def test_routes_virtualization_support_result(self, mock_connection):
        """Test that virtualization support results are routed correctly."""
        message_data = {
            "result": {
                "supported_types": ["lxd", "kvm"],
                "capabilities": {"nested": True},
            }
        }

        with patch(
            "backend.api.handlers.handle_virtualization_support_update",
            new_callable=AsyncMock,
        ) as mock_handler:
            with patch("backend.persistence.db.get_db") as mock_get_db:
                mock_session = MagicMock()
                mock_get_db.return_value = iter([mock_session])
                mock_handler.return_value = {"status": "processed"}

                await handle_command_result(mock_session, mock_connection, message_data)

                mock_handler.assert_called_once()

    @pytest.mark.asyncio
    async def test_routes_child_hosts_list_result(self, mock_connection):
        """Test that child hosts list results are routed correctly."""
        message_data = {
            "result": {
                "child_hosts": [
                    {"name": "vm1", "type": "kvm"},
                    {"name": "container1", "type": "lxd"},
                ]
            }
        }

        with patch(
            "backend.api.handlers.handle_child_hosts_list_update",
            new_callable=AsyncMock,
        ) as mock_handler:
            with patch("backend.persistence.db.get_db") as mock_get_db:
                mock_session = MagicMock()
                mock_get_db.return_value = iter([mock_session])
                mock_handler.return_value = {"status": "processed"}

                await handle_command_result(mock_session, mock_connection, message_data)

                mock_handler.assert_called_once()

    @pytest.mark.asyncio
    async def test_routes_child_host_start_result(self, mock_connection):
        """Test that child host start results are routed correctly."""
        message_data = {
            "command_type": "start_child_host",
            "result": {"child_name": "vm1", "child_type": "kvm", "status": "running"},
        }

        with patch(
            "backend.api.handlers.child_host_handlers.handle_child_host_start_result",
            new_callable=AsyncMock,
        ) as mock_handler:
            with patch("backend.persistence.db.get_db") as mock_get_db:
                mock_session = MagicMock()
                mock_get_db.return_value = iter([mock_session])
                mock_handler.return_value = {"status": "processed"}

                await handle_command_result(mock_session, mock_connection, message_data)

                mock_handler.assert_called_once()

    @pytest.mark.asyncio
    async def test_routes_child_host_stop_result(self, mock_connection):
        """Test that child host stop results are routed correctly."""
        message_data = {
            "command_type": "stop_child_host",
            "result": {"child_name": "vm1", "child_type": "kvm", "status": "stopped"},
        }

        with patch(
            "backend.api.handlers.child_host_handlers.handle_child_host_stop_result",
            new_callable=AsyncMock,
        ) as mock_handler:
            with patch("backend.persistence.db.get_db") as mock_get_db:
                mock_session = MagicMock()
                mock_get_db.return_value = iter([mock_session])
                mock_handler.return_value = {"status": "processed"}

                await handle_command_result(mock_session, mock_connection, message_data)

                mock_handler.assert_called_once()

    @pytest.mark.asyncio
    async def test_routes_child_host_restart_result(self, mock_connection):
        """Test that child host restart results are routed correctly."""
        message_data = {
            "command_type": "restart_child_host",
            "result": {"child_name": "vm1", "child_type": "kvm", "status": "running"},
        }

        with patch(
            "backend.api.handlers.child_host_handlers.handle_child_host_restart_result",
            new_callable=AsyncMock,
        ) as mock_handler:
            with patch("backend.persistence.db.get_db") as mock_get_db:
                mock_session = MagicMock()
                mock_get_db.return_value = iter([mock_session])
                mock_handler.return_value = {"status": "processed"}

                await handle_command_result(mock_session, mock_connection, message_data)

                mock_handler.assert_called_once()

    @pytest.mark.asyncio
    async def test_routes_child_host_delete_result(self, mock_connection):
        """Test that child host delete results are routed correctly."""
        message_data = {
            "command_type": "delete_child_host",
            "result": {"child_name": "vm1", "child_type": "kvm"},
        }

        with patch(
            "backend.api.handlers.child_host_handlers.handle_child_host_delete_result",
            new_callable=AsyncMock,
        ) as mock_handler:
            with patch("backend.persistence.db.get_db") as mock_get_db:
                mock_session = MagicMock()
                mock_get_db.return_value = iter([mock_session])
                mock_handler.return_value = {"status": "processed"}

                await handle_command_result(mock_session, mock_connection, message_data)

                mock_handler.assert_called_once()

    @pytest.mark.asyncio
    async def test_routes_package_collection_result(self, mock_connection):
        """Test that package collection results are routed correctly."""
        message_data = {
            "packages": [{"name": "nginx", "version": "1.24"}],
            "package_managers": ["apt"],
        }

        with patch(
            "backend.api.handlers.handle_package_collection",
            new_callable=MagicMock,
        ) as mock_handler:
            with patch("backend.persistence.db.get_db") as mock_get_db:
                mock_session = MagicMock()
                mock_get_db.return_value = iter([mock_session])
                mock_handler.return_value = {"status": "processed"}

                await handle_command_result(mock_session, mock_connection, message_data)

                mock_handler.assert_called_once()

    @pytest.mark.asyncio
    async def test_returns_ack_for_regular_command(self, mock_connection):
        """Test that regular command results return acknowledgment."""
        message_data = {
            "result": {"status": "success"},
        }

        result = await handle_command_result(MagicMock(), mock_connection, message_data)

        assert result["message_type"] == "command_result_ack"
        assert "timestamp" in result

    @pytest.mark.asyncio
    async def test_apply_updates_result_not_routed_to_package_collection(
        self, mock_connection
    ):
        """Regression: ``apply_updates`` results carry ``packages`` as a list
        of package names, NOT a dict keyed by manager.  The router used to
        unconditionally hand any payload with a ``packages`` key to
        ``handle_package_collection``, which then crashed with
        ``'list' object has no attribute 'keys'``.  After the dict-shape
        check, this path must short-circuit to the regular ack."""
        message_data = {
            "command_id": "abc-123",
            "success": True,
            "result": {
                "result": "Updates started in background",
                "packages": [
                    "libnss-systemd",
                    "libpam-systemd",
                    "linux-image-virtual",
                ],
            },
            "error": None,
            "exit_code": None,
        }

        db = MagicMock()
        db.get.return_value = None  # no stored Pro+ correlation for this command
        db.query.return_value.filter.return_value.first.return_value = None
        with patch(
            "backend.api.handlers.handle_package_collection",
            new_callable=MagicMock,
        ) as mock_handler:
            result = await handle_command_result(db, mock_connection, message_data)

        mock_handler.assert_not_called()
        assert result["message_type"] == "command_result_ack"

    @pytest.mark.asyncio
    async def test_null_data_without_command_type_is_acknowledged(
        self, mock_connection
    ):
        """Regression: a result carrying ``"data": null`` and no top-level
        ``command_type`` crashed with ``'NoneType' object has no attribute
        'get'`` when the shape routing read the command type straight from
        ``data``.  It must fall through to the regular ack."""
        message_data = {"data": None, "result": {"status": "success"}}

        result = await handle_command_result(MagicMock(), mock_connection, message_data)

        assert result["message_type"] == "command_result_ack"


class TestHandleConfigAcknowledgment:
    """Test cases for handle_config_acknowledgment function."""

    @pytest.mark.asyncio
    async def test_returns_config_ack_received(self, mock_connection):
        """Test that config acknowledgment returns proper response."""
        message_data = {"status": "applied"}

        result = await handle_config_acknowledgment(mock_connection, message_data)

        assert result["message_type"] == "config_ack_received"
        assert "timestamp" in result

    @pytest.mark.asyncio
    async def test_handles_unknown_status(self, mock_connection):
        """Test that unknown status is handled gracefully."""
        message_data = {}

        result = await handle_config_acknowledgment(mock_connection, message_data)

        assert result["message_type"] == "config_ack_received"


class TestHandleDiagnosticResult:
    """Test cases for handle_diagnostic_result function."""

    @pytest.mark.asyncio
    async def test_processes_diagnostic_result(self, mock_connection, session):
        """Test that diagnostic result is processed."""
        message_data = {
            "data": {"cpu": "50%", "memory": "4GB"},
        }

        with patch(
            "backend.api.diagnostics.process_diagnostic_result",
            new_callable=AsyncMock,
        ) as mock_process:
            result = await handle_diagnostic_result(
                session, mock_connection, message_data
            )

            mock_process.assert_called_once_with(session, message_data)
            assert result["message_type"] == "diagnostic_result_ack"
            assert result["status"] == "processed"

    @pytest.mark.asyncio
    async def test_handles_processing_error(self, mock_connection, session):
        """Test that processing errors are handled gracefully."""
        message_data = {"data": {}}

        with patch(
            "backend.api.diagnostics.process_diagnostic_result",
            new_callable=AsyncMock,
        ) as mock_process:
            mock_process.side_effect = Exception("Processing error")

            result = await handle_diagnostic_result(
                session, mock_connection, message_data
            )

            assert result["message_type"] == "error"
            assert result["error_type"] == "operation_failed"


class TestHandleCommandAcknowledgment:
    """Test cases for handle_command_acknowledgment function."""

    @pytest.mark.asyncio
    async def test_marks_message_as_acknowledged(self, mock_connection, session):
        """Test that acknowledged message is marked as completed."""
        message_data = {"message_id": "msg-123"}

        with patch(
            "backend.websocket.queue_manager.server_queue_manager"
        ) as mock_queue:
            mock_queue.mark_acknowledged.return_value = True

            result = await handle_command_acknowledgment(
                session, mock_connection, message_data
            )

            mock_queue.mark_acknowledged.assert_called_once_with("msg-123", db=session)
            assert result["message_type"] == "command_acknowledgment_received"
            assert result["message_id"] == "msg-123"

    @pytest.mark.asyncio
    async def test_handles_missing_message_id(self, mock_connection, session):
        """Test that missing message_id returns error."""
        message_data = {}

        result = await handle_command_acknowledgment(
            session, mock_connection, message_data
        )

        assert result["message_type"] == "error"
        assert result["error_type"] == "missing_message_id"

    @pytest.mark.asyncio
    async def test_handles_mark_failed(self, mock_connection, session):
        """Test that failed mark returns success but logs warning."""
        message_data = {"message_id": "msg-123"}

        with patch(
            "backend.websocket.queue_manager.server_queue_manager"
        ) as mock_queue:
            mock_queue.mark_acknowledged.return_value = False

            result = await handle_command_acknowledgment(
                session, mock_connection, message_data
            )

            # Should still return success response
            assert result["message_type"] == "command_acknowledgment_received"
