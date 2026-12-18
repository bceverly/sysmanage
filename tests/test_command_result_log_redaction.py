# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""28.5 secrets: a command result's content never reaches the INFO log."""

import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api import message_handlers


@pytest.mark.asyncio
async def test_command_result_content_is_not_logged_at_info(caplog):
    secret = "hunter2-script-output-token"
    message = {
        "command_id": "c-1",
        "success": True,
        "result": {"stdout": secret},
        "error": None,
    }
    connection = SimpleNamespace(hostname="h1", host_id=None)
    caplog.set_level(logging.DEBUG, logger="backend.api.message_handlers")
    with patch.object(
        message_handlers, "_answers_another_hosts_command", return_value=False
    ), patch.object(message_handlers, "_close_out_command"), patch.object(
        message_handlers, "route_to_proplus", return_value=True
    ):
        await message_handlers.handle_command_result(None, connection, message)
    assert "c-1" in caplog.text
    assert secret not in caplog.text
