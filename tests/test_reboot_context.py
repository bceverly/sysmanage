# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A host's page shows why it needs a reboot and whether Livepatch lets it
wait (t14, 2026-12-01: "Reboot required", and nothing more)."""

from datetime import datetime

from backend.persistence import models
from backend.services import agent_activity, reboot_context, reboot_deferrals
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


def test_a_deferred_reboot_is_shown_from_the_heartbeat(session):
    host = _host(session, fqdn="macbookair")
    assert reboot_context.deferral(host) == {"reboot_deferred": None}
    agent_activity.note(host, {"running": None, "waiting": [],
                               "reboot_deferred": {"kind": "reboot"}},
                        datetime.utcnow())  # fmt: skip
    assert reboot_context.deferral(host)["reboot_deferred"]["kind"] == "reboot"


def test_the_deferral_is_audited_as_deferred(session):
    """Command history says the reboot waits and on what (2026-12-20)."""
    host = _host(session, fqdn="macbookair")
    message = {"command_id": "c1", "result": {
        "deferred": True, "waiting_for": {"action": "verify"},
        "deadline": "2026-12-21T00:00:00Z"}}  # fmt: skip
    assert reboot_deferrals.record_result(session, host.id, message) is True
    session.commit()
    entry = session.query(models.AuditLog).filter(
        models.AuditLog.entity_id == str(host.id)).one()  # fmt: skip
    assert "deferred" in entry.description and "verify" in entry.description
    assert entry.result == "SUCCESS"
    assert not reboot_deferrals.record_result(session, host.id, {"result": {}})
    assert not reboot_deferrals.record_result(session, None, message)
    assert not reboot_deferrals.record_result(session, host.id, "junk")
