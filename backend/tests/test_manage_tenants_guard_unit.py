# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Unit tests of backend/security/manage_tenants_guard.py (ROADMAP 28.5): only
a holder of Manage Tenants can grant or remove it.  The routes that call it
are tested end to end in tests/test_manage_tenants_grant_guard.py."""

from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.security import manage_tenants_guard as guard

MT = "mt-role-id"


def _db(role_id=MT):
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = (
        (role_id,) if role_id else None
    )
    return db


@pytest.mark.parametrize("before,after", [([], [MT]), ([MT], []), (["x", MT], ["x"])])
def test_adding_or_removing_it_needs_the_role(before, after):
    with patch.object(guard, "check_user_has_role", return_value=False):
        with pytest.raises(HTTPException) as caught:
            guard.refuse_change(_db(), "caller", before, after)
    assert caught.value.status_code == 403
    assert "Manage Tenants" in caught.value.detail


@pytest.mark.parametrize("before,after", [([], [MT]), ([MT], [])])
def test_a_holder_may_add_or_remove_it(before, after):
    with patch.object(guard, "check_user_has_role", return_value=True):
        guard.refuse_change(_db(), "caller", before, after)


@pytest.mark.parametrize(
    "before,after", [([], ["x"]), ([MT], [MT, "x"]), ([MT, "x"], [MT])]
)
def test_other_changes_need_nothing_more(before, after):
    with patch.object(guard, "check_user_has_role", return_value=False) as check:
        guard.refuse_change(_db(), "caller", before, after)
    check.assert_not_called()


def test_no_such_role_in_the_database_refuses_nothing():
    with patch.object(guard, "check_user_has_role", return_value=False):
        guard.refuse_change(_db(role_id=None), "caller", [], ["x"])


def test_a_mapping_to_it_needs_the_role():
    caller = MagicMock()
    caller.has_role.return_value = False
    with pytest.raises(HTTPException):
        guard.refuse_mapping(caller, "Manage  tenants")
    guard.refuse_mapping(caller, "View Report")
    caller.has_role.return_value = True
    guard.refuse_mapping(caller, "Manage Tenants")


def test_only_a_new_grant_is_audited():
    user = MagicMock(id="u1", userid="sso@example.com")
    with patch.object(guard.AuditService, "log") as log:
        guard.audit_sign_in_grant(MagicMock(), user, {"Manage Tenants": 7}, {7}, "p")
        guard.audit_sign_in_grant(MagicMock(), user, {"View Report": 8}, set(), "p")
        log.assert_not_called()
        guard.audit_sign_in_grant(MagicMock(), user, {"Manage Tenants": 7}, set(), "p")
    log.assert_called_once()
    assert log.call_args.kwargs["details"]["role"] == "Manage Tenants"
