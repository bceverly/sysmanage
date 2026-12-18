# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The observability engine's audit adapter records the real verb.

Custom metrics are the engine's only create/update/delete, and every one of
them used to be written as EXECUTE/HOST (28.2), so the audit log could not
tell a new metric from a deploy.
"""

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from backend.api import proplus_routes_mounts as mounts
from backend.services.audit_service import ActionType, EntityType


@contextmanager
def _captured():
    session = MagicMock()
    with patch.object(
        mounts, "get_session_local", return_value=MagicMock(return_value=session)
    ):
        session.__enter__ = MagicMock(return_value=session)
        session.__exit__ = MagicMock(return_value=None)
        with patch("backend.services.audit_service.AuditService.log") as log:
            yield log


@pytest.mark.parametrize(
    "action, expected",
    [
        ("create", (ActionType.CREATE, EntityType.SCRIPT)),
        ("update", (ActionType.UPDATE, EntityType.SCRIPT)),
        ("delete", (ActionType.DELETE, EntityType.SCRIPT)),
        ("execute", (ActionType.EXECUTE, EntityType.HOST)),
    ],
)
def test_each_verb_is_recorded_as_itself(action, expected):
    with _captured() as log:
        mounts._make_observability_audit_log_fn()(
            action=action,
            entity_id="m1",
            entity_name="disk_free",
            description="d",
            current_user="op@invalid",
        )
    kwargs = log.call_args.kwargs
    assert (kwargs["action_type"], kwargs["entity_type"]) == expected
