# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The Package Updates page's counters and the bell count what the page
lists: OS upgrades have their own page and their own count.  A pending macOS
upgrade made production say 3 updates on 2 hosts over a list of 2 updates on
1 host (2026-12-03)."""

import uuid
from datetime import datetime, timezone

from backend.persistence import models


def _host(session, name):
    host = models.Host(id=uuid.uuid4(), fqdn=name, ipv4="192.0.2.1", active=True,
                       status="up", approval_status="approved",
                       last_access=datetime.now(timezone.utc).replace(tzinfo=None))  # fmt: skip
    session.add(host)
    return host


def _update(host, name, manager, kind="enhancement"):
    return models.PackageUpdate(host_id=host.id, package_name=name, current_version="1",
                                available_version="2", package_manager=manager,
                                update_type=kind, status="available")  # fmt: skip


def test_os_upgrades_are_counted_apart(client, session, auth_headers):
    windows, mac = _host(session, "x13s.example"), _host(session, "mac.example")
    session.add_all([
        _update(windows, "Defender definitions", "Windows Update"),
        _update(windows, "Lenovo driver", "Windows Update", "security"),
        _update(mac, "macOS Tahoe 26.2", "macos-upgrade"),
    ])  # fmt: skip
    session.commit()
    data = client.get("/api/v1/updates/summary", headers=auth_headers).json()
    assert (data["total_updates"], data["hosts_with_updates"]) == (2, 1)
    assert (data["security_updates"], data["application_updates"]) == (1, 1)
    assert data["os_upgrades"] == 1
