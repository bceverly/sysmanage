# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""An update keeps the time it was first seen across reports (ROADMAP 26.3):
the waiting period before applying it counts from there, and every report
used to reset it to "now"."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from backend.api.handlers.software_package_handlers import (
    handle_package_updates_update,
)
from backend.persistence import models


def _report(version):
    return {
        "available_updates": [
            {"package_name": "openssl", "package_manager": "apt",
             "current_version": "3.0.1", "available_version": version,
             "is_security_update": True},  # fmt: skip
        ]
    }


def _seen(session, host):
    session.expire_all()
    return session.query(models.PackageUpdate).filter_by(host_id=host.id).one()


@pytest.mark.asyncio
async def test_the_first_sighting_survives_later_reports(session):
    host = models.Host(fqdn="web1", ipv4="10.0.0.1", active=True, status="up",
                       approval_status="approved")  # fmt: skip
    session.add(host)
    session.commit()
    conn = SimpleNamespace(host_id=host.id, is_mock_connection=True)

    await handle_package_updates_update(session, conn, _report("3.0.2"))
    first = _seen(session, host)
    week_ago = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=7)
    first.discovered_at = week_ago
    session.commit()

    await handle_package_updates_update(session, conn, _report("3.0.2"))
    assert _seen(session, host).discovered_at == week_ago

    await handle_package_updates_update(session, conn, _report("3.0.3"))
    assert _seen(session, host).discovered_at > week_ago  # a new version, a new clock


@pytest.mark.asyncio
async def test_an_update_that_restarts_the_host_is_stored_as_such(session):
    """macbookair, 2026-12-01: macOS 15.8.3 showed no restart -- the handler
    stored requires_reboot=False for every update."""
    host = models.Host(fqdn="mac", ipv4="10.0.0.2", active=True, status="up",
                       approval_status="approved")  # fmt: skip
    session.add(host)
    session.commit()
    conn = SimpleNamespace(host_id=host.id, is_mock_connection=True)
    report = {"available_updates": [
        {"package_name": "macOS Sequoia 15.8.3", "package_manager": "mac_app_store",
         "current_version": "15.6.1", "available_version": "15.8.3",
         "is_system_update": True, "requires_reboot": True},
        {"package_name": "Safari", "package_manager": "mac_app_store",
         "current_version": "18.6", "available_version": "27.2"},
    ]}  # fmt: skip
    await handle_package_updates_update(session, conn, report)
    session.expire_all()
    rows = {r.package_name: r.requires_reboot for r in
            session.query(models.PackageUpdate).filter_by(host_id=host.id)}  # fmt: skip
    assert rows == {"macOS Sequoia 15.8.3": True, "Safari": False}
