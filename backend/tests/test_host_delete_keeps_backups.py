# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Deleting a host keeps the record of its backups first (ROADMAP 28.24),
and a failure to keep it never stops the deletion."""

import uuid
from unittest.mock import MagicMock, patch

from backend.services import backup_gone
from backend.tests.test_host_management_api import (  # pylint: disable=unused-import
    TEST_CONFIG,
    create_mock_session_context,
)


def _admin():
    user = MagicMock()
    user.id = uuid.uuid4()
    user._role_cache = object()  # pylint: disable=protected-access
    user.has_role.return_value = True
    return user


def _delete(host_id, retain):
    from backend.api.host import delete_host  # pylint: disable=import-outside-toplevel

    host = MagicMock()
    host.id, host.fqdn = host_id, "gone.example.com"
    session = MagicMock()
    session.query.return_value.filter.return_value.first.return_value = _admin()
    session.query.return_value.filter.return_value.all.return_value = [host]
    ctx = create_mock_session_context(session)
    with patch("backend.config.config.get_config", return_value=TEST_CONFIG), patch(
        "backend.api.host.db"
    ), patch("backend.api.host.sessionmaker", return_value=ctx), patch(
        "backend.persistence.partitions.request_sessionmaker", return_value=ctx
    ), patch(
        "backend.api.host.AuditService"
    ), patch(
        # host_removal's own audit entry: never the real database
        "backend.services.host_removal.AuditService"
    ), patch.object(
        backup_gone, "retain_host", side_effect=retain
    ) as kept:
        result = delete_host(str(host_id), "admin@example.com")
    return result, kept, session


def test_the_record_is_kept_before_the_host_goes():
    host_id = uuid.uuid4()
    result, kept, session = _delete(host_id, lambda *a: 1)
    assert result == {"result": True}
    kept.assert_called_once_with(session, str(host_id), "admin@example.com")
    session.commit.assert_called()


def test_retain_host_swallows_its_own_errors():
    session = MagicMock()
    session.begin_nested.side_effect = RuntimeError("database gone")
    assert backup_gone.retain_host(session, uuid.uuid4(), "x") == 0
