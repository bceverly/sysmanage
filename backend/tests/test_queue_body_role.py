# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Queue message bodies need View Queue Message Bodies (2026-12-23), not
Delete Queue Message: the delete role alone no longer shows them."""

import asyncio
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.api import queue
from backend.security.roles import SecurityRoles


class _User:  # pylint: disable=too-few-public-methods
    def __init__(self, *roles):
        self.roles = set(roles)

    def has_role(self, role):
        return role in self.roles


def test_view_role_reads_bodies():
    assert queue._may_read_bodies(  # pylint: disable=protected-access
        _User(SecurityRoles.VIEW_QUEUE_MESSAGE_BODIES)
    )


def test_delete_role_alone_does_not_read_bodies():
    assert not queue._may_read_bodies(  # pylint: disable=protected-access
        _User(SecurityRoles.DELETE_QUEUE_MESSAGE)
    )


def test_detail_refused_without_the_view_role_names_it():
    with pytest.raises(HTTPException) as caught:
        asyncio.run(
            queue.get_message_details("m1", _User(SecurityRoles.DELETE_QUEUE_MESSAGE))
        )
    assert caught.value.status_code == 403
    assert "View Queue Message Bodies" in caught.value.detail


def test_list_passes_the_view_role_through():
    with patch.object(queue, "_get_failed_messages_sync", return_value=[]) as sync:
        asyncio.run(
            queue.get_failed_messages(_User(SecurityRoles.DELETE_QUEUE_MESSAGE))
        )
        asyncio.run(
            queue.get_failed_messages(_User(SecurityRoles.VIEW_QUEUE_MESSAGE_BODIES))
        )
    assert [c.args for c in sync.call_args_list] == [(False,), (True,)]
