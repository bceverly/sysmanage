# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A host's page shows why it needs a reboot and whether Livepatch lets it
wait (t14, 2026-12-01: "Reboot required", and nothing more)."""

from datetime import datetime

from backend.persistence import models
from backend.services import reboot_context
from tests.services.test_backup_results import _host

NOW = datetime(2026, 12, 1, 15, 0)


def test_livepatch_state_is_read_when_livepatch_is_on(session):
    host = _host(session, fqdn="t14")
    assert reboot_context.livepatch(session, host) == {"livepatch": None}
    session.add(models.UbuntuProInfo(
        host_id=host.id, attached=True, livepatch_enabled=True,
        livepatch_patch_state="applied", livepatch_check_state="checked",
        livepatch_kernel="7.0.0-30-generic", created_at=NOW, updated_at=NOW,
    ))  # fmt: skip
    session.commit()
    assert reboot_context.livepatch(session, host) == {
        "livepatch": {"patch_state": "applied", "check_state": "checked",
                      "kernel": "7.0.0-30-generic"}  # fmt: skip
    }


def test_livepatch_off_says_nothing(session):
    host = _host(session, fqdn="web")
    session.add(models.UbuntuProInfo(host_id=host.id, attached=True,
                                     livepatch_enabled=False, created_at=NOW,
                                     updated_at=NOW))  # fmt: skip
    session.commit()
    assert reboot_context.livepatch(session, host) == {"livepatch": None}
