# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Tests for backend/api/advisory_actions.py -- install by advisory (Phase 14.1)."""

import uuid
from types import SimpleNamespace
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.api import advisory_actions as mod
from backend.api.advisory_actions import AdvisoryInstallRequest, install_by_advisory
from backend.persistence.models import HostApplicableAdvisory
from backend.security.roles import SecurityRoles

NOW = datetime(2026, 7, 12, 12, 0)


def _user(*roles):
    granted = set(roles)
    return SimpleNamespace(has_role=lambda role: role in granted)


@pytest.fixture(autouse=True)
def _role_holder():
    """Every test acts as a user holding both roles the route can need."""
    with patch.object(
        mod,
        "load_user_on_main",
        return_value=_user(
            SecurityRoles.ADD_PACKAGE, SecurityRoles.APPLY_SOFTWARE_UPDATE
        ),
    ) as loaded:
        yield loaded


def _seed(db, host_id, advisory_id, packages, status="applicable", source=None):
    for name in packages:
        db.add(
            HostApplicableAdvisory(
                host_id=host_id,
                advisory_id=advisory_id,
                advisory_identifier="USN-1-1",
                source=source,
                package_name=name,
                status=status,
                computed_at=NOW,
            )
        )
    db.commit()


@pytest.mark.asyncio
async def test_unlicensed_is_402(db_session):
    with patch.object(mod.license_service, "has_feature", return_value=False):
        with pytest.raises(HTTPException) as exc:
            install_by_advisory(
                str(uuid.uuid4()),
                AdvisoryInstallRequest(advisory_id=str(uuid.uuid4())),
                db=db_session,
                current_user="admin@example.com",
            )
    assert exc.value.status_code == 402


@pytest.mark.asyncio
async def test_no_applicable_rows_is_404(db_session):
    with patch.object(mod.license_service, "has_feature", return_value=True):
        with pytest.raises(HTTPException) as exc:
            install_by_advisory(
                str(uuid.uuid4()),
                AdvisoryInstallRequest(advisory_id=str(uuid.uuid4())),
                db=db_session,
                current_user="admin@example.com",
            )
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_dispatches_package_set(db_session):
    host_id = uuid.uuid4()
    advisory_id = uuid.uuid4()
    _seed(db_session, host_id, advisory_id, ["openssl", "libssl"])

    with patch.object(
        mod.license_service, "has_feature", return_value=True
    ), patch.object(
        mod, "install_packages_operation", new=MagicMock(return_value={"ok": True})
    ) as install:
        result = install_by_advisory(
            str(host_id),
            AdvisoryInstallRequest(advisory_id=str(advisory_id)),
            db=db_session,
            current_user="admin@example.com",
        )

    assert result == {"ok": True}
    # install_packages_operation(host_id, request, db, current_user)
    call = install.call_args
    request = call.args[1]
    assert sorted(request.package_names) == ["libssl", "openssl"]
    assert request.requested_by == "admin@example.com"


@pytest.mark.asyncio
async def test_openbsd_dispatches_syspatch_not_install(db_session):
    """OpenBSD errata remediate via a queued ``apply_updates`` (syspatch) command,
    NOT the package-install path."""
    host_id = uuid.uuid4()
    advisory_id = uuid.uuid4()
    _seed(
        db_session,
        host_id,
        advisory_id,
        ["001_xmss", "002_ssh"],
        source="openbsd",
    )

    captured = {}

    class _FakeQueue:
        def enqueue_message(self, **kwargs):
            captured.update(kwargs)

    with patch.object(
        mod.license_service, "has_feature", return_value=True
    ), patch.object(
        mod, "install_packages_operation", new=MagicMock()
    ) as install, patch(
        "backend.websocket.queue_operations.QueueOperations",
        return_value=_FakeQueue(),
    ), patch(
        "backend.websocket.messages.create_command_message",
        side_effect=lambda ct, params: {"command_type": ct, "parameters": params},
    ), patch.object(
        mod,
        "load_user_on_main",
        return_value=_user(SecurityRoles.APPLY_SOFTWARE_UPDATE),
    ):
        result = install_by_advisory(
            str(host_id),
            AdvisoryInstallRequest(advisory_id=str(advisory_id)),
            db=db_session,
            current_user="admin@example.com",
        )

    install.assert_not_called()  # NOT the pkg-install path
    assert result["success"] is True
    assert result["packages_count"] == 2
    assert captured["message_type"] == "command"
    cmd = captured["message_data"]
    assert cmd["command_type"] == "apply_updates"
    pkgs = cmd["parameters"]["packages"]
    assert {p["package_name"] for p in pkgs} == {"001_xmss", "002_ssh"}
    assert all(p["package_manager"] == "syspatch" for p in pkgs)


@pytest.mark.asyncio
async def test_openbsd_syspatch_refuses_a_user_without_the_role(db_session):
    """ROADMAP 28.1: the syspatch path queued apply_updates with no role check
    (the package path is checked for ADD_PACKAGE by install_packages_operation)."""
    host_id = uuid.uuid4()
    advisory_id = uuid.uuid4()
    _seed(db_session, host_id, advisory_id, ["001_xmss"], source="openbsd")

    with patch.object(
        mod.license_service, "has_feature", return_value=True
    ), patch.object(mod, "_dispatch_openbsd_syspatch") as dispatch, patch.object(
        mod, "load_user_on_main", return_value=_user(SecurityRoles.ADD_PACKAGE)
    ) as loaded:
        with pytest.raises(HTTPException) as exc:
            install_by_advisory(
                str(host_id),
                AdvisoryInstallRequest(advisory_id=str(advisory_id)),
                db=db_session,
                current_user="packager@example.com",
            )
    assert exc.value.status_code == 403
    assert "APPLY_SOFTWARE_UPDATE" in exc.value.detail
    dispatch.assert_not_called()
    loaded.assert_called_once_with("packager@example.com")


@pytest.mark.asyncio
async def test_a_user_with_neither_role_is_refused_before_any_lookup(
    db_session, _role_holder
):
    """ROADMAP 28.5: the route answered 404 (no applicable advisory) to a user
    who may not install anything, so the refusal depended on, and revealed,
    what the host had.  It is now 403 first, whatever the host has."""
    _role_holder.return_value = _user(SecurityRoles.VIEW_HOST_DETAILS)
    with patch.object(mod.license_service, "has_feature", return_value=True):
        with pytest.raises(HTTPException) as exc:
            install_by_advisory(
                str(uuid.uuid4()),
                AdvisoryInstallRequest(advisory_id=str(uuid.uuid4())),
                db=db_session,
                current_user="viewer@example.com",
            )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_ignores_non_applicable_status(db_session):
    host_id = uuid.uuid4()
    advisory_id = uuid.uuid4()
    _seed(db_session, host_id, advisory_id, ["resolved-pkg"], status="resolved")

    with patch.object(mod.license_service, "has_feature", return_value=True):
        with pytest.raises(HTTPException) as exc:
            install_by_advisory(
                str(host_id),
                AdvisoryInstallRequest(advisory_id=str(advisory_id)),
                db=db_session,
                current_user="admin@example.com",
            )
    assert exc.value.status_code == 404
