# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""POST /api/updates/execute refuses a user without APPLY_SOFTWARE_UPDATE.

The route's catch-all ``except Exception`` used to swallow its own 403 and
answer 500 "Failed to execute updates", so a permission problem looked like
a server fault.
"""

from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.api.updates import execution_routes
from backend.api.updates.models import UpdateExecutionRequest

MOD = "backend.api.updates.execution_routes"
HOST_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def test_a_user_without_the_role_is_a_403_not_a_500():
    user = MagicMock()
    user.has_role.return_value = False
    session_factory = MagicMock()
    request = UpdateExecutionRequest(host_ids=[HOST_ID], package_names=["bash"])
    with patch(f"{MOD}.request_sessionmaker", return_value=session_factory), patch(
        f"{MOD}.load_user_on_main", return_value=user
    ):
        with pytest.raises(HTTPException) as exc:
            execution_routes.execute_updates(request, current_user="a@b.example")
    assert exc.value.status_code == 403
