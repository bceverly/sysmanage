# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A Windows host is not "does not apply" for backups (ROADMAP 28.16 G19):
the reason says plainly that Windows backups are not built yet."""

import json
from types import SimpleNamespace

from backend.services import backup_jobs


def _host(platform, not_applicable):
    report = {
        "schema_version": 1,
        "capabilities": ["inventory"],
        "commands": ["get_system_info"],
        "unavailable": {},
        "partial": {},
        "not_applicable": not_applicable,
    }
    return SimpleNamespace(platform=platform, agent_capabilities=json.dumps(report))


def test_windows_backups_say_they_are_not_built_yet():
    host = _host("Windows", {"backup": "wrong_platform"})
    assert backup_jobs.equipped(host) == (False, "windows_not_built")


def test_other_inapplicable_hosts_keep_the_agents_reason():
    host = _host("Linux", {"backup": "wrong_platform"})
    assert backup_jobs.equipped(host) == (False, "wrong_platform")
