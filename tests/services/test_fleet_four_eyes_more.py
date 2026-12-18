# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power (ROADMAP 28.5): the other routes that act
on many hosts at once -- package manager repair, antivirus deployment, backup
equip, smartmontools install and the fleet clock resync -- wait for a second
approver above the threshold, and approving runs the same request through
the same route, as the approver."""

# pylint: disable=redefined-outer-name,unused-argument

from unittest.mock import patch

import pytest

from backend.api import antivirus_status as av_api
from backend.api import backups_equip as equip_api
from backend.api import backups_four_eyes as eyes_api
from backend.api import hardware_health as hw_api
from backend.api import package_manager_repair as repair_api
from backend.api import time_sync_resync as resync_api
from backend.security.roles import SecurityRoles
from backend.services import backup_four_eyes as four_eyes
from tests.services.test_fleet_four_eyes import (  # noqa: F401  pylint: disable=unused-import
    _hosts,
    _person,
    ops_engine,
    setting,
)
from tests.test_backups_api import _status

ROLES = (
    SecurityRoles.APPLY_SOFTWARE_UPDATE,
    SecurityRoles.DEPLOY_ANTIVIRUS,
    SecurityRoles.MANAGE_BACKUPS,
    SecurityRoles.MANAGE_HARDWARE_HEALTH,
    SecurityRoles.ADD_PACKAGE,
    SecurityRoles.RESYNC_HOST_CLOCK,
)
ALICE = _person("alice@example.com", *ROLES)
BOB = _person("bob@example.com", *ROLES)
NOBODY = _person("eve@example.com")


def _held_then_approved(session, ask):
    held = ask(ALICE)
    assert held["status"] == four_eyes.AWAITING and held["hosts"] == 4
    return eyes_api.approve_restore(held["request_id"], session, BOB)


def test_package_manager_repair(session, ops_engine, setting):
    ids = [str(h.id) for h in _hosts(session, 4)]
    started = []
    with patch.object(
        repair_api.repair,
        "start",
        lambda _db, h: started.append(str(h.id)) or ("c", None),
    ):
        out = _held_then_approved(
            session,
            lambda who: repair_api.repair_package_managers(
                repair_api.RepairBody(host_ids=ids), session, who
            ),
        )
    assert sorted(started) == sorted(ids) and out["result"]["started"] == 4


def test_backup_equip(session, ops_engine, setting):
    ids = [str(h.id) for h in _hosts(session, 4)]
    started = []

    def start(_db, host, _user, upgrade=False):
        started.append((str(host.id), upgrade))
        return "c", None

    with patch.object(equip_api.equip, "start", start):
        _held_then_approved(
            session,
            lambda who: equip_api.bulk_backup_equip(
                equip_api.BulkEquipBody(host_ids=ids, upgrade=True), session, who
            ),
        )
    assert sorted(started) == sorted((i, True) for i in ids)


def test_smartmontools_install(session, ops_engine, setting):
    hosts = _hosts(session, 5)
    wanted = [str(h.id) for h in hosts[:4]]
    queued = []
    with patch.object(
        hw_api.smartmontools_install, "recommended_hosts", lambda _db: hosts
    ), patch.object(
        hw_api.smartmontools_install,
        "queue_install",
        lambda _db, h, _actor: queued.append(str(h.id)),
    ):
        out = _held_then_approved(
            session,
            lambda who: hw_api.install_smartmontools(
                hw_api.InstallRequest(host_ids=wanted), session, who
            ),
        )
    assert sorted(queued) == sorted(wanted) and out["result"]["queued"] == 4


def test_fleet_clock_resync(session, ops_engine, setting):
    hosts = _hosts(session, 4)
    asked = []

    def evaluate(_db, rows):
        return None, [(h, None, resync_api.clock_status.STATUS_CRITICAL) for h in rows]

    def request(_db, targets, _who, batch_id=None):
        asked.append(sorted(str(h.id) for h in targets))
        return [], []

    with patch.object(resync_api.clock_status, "evaluate", evaluate), patch.object(
        resync_api.clock_resync, "request", request
    ), patch.object(resync_api.clock_resync, "release", lambda _db: None):
        _held_then_approved(
            session,
            lambda who: resync_api.resync_fleet(resync_api.BulkBody(), session, who),
        )
    assert asked == [sorted(str(h.id) for h in hosts)]


@pytest.mark.asyncio
async def test_antivirus_deploy_and_the_approver_needs_the_role(
    session, ops_engine, setting
):
    ids = [str(h.id) for h in _hosts(session, 4)]
    deployed = []
    with patch.object(
        av_api, "_deploy_to_host", lambda _run, host_id: deployed.append(host_id)
    ):
        held = av_api.deploy_antivirus(
            av_api.AntivirusDeployRequest(host_ids=ids), session, ALICE
        )
        assert held["status"] == four_eyes.AWAITING and deployed == []
        assert (
            await _status(
                lambda: eyes_api.approve_restore(held["request_id"], session, NOBODY)
            )
            == 403
        )
        out = eyes_api.approve_restore(held["request_id"], session, BOB)
    assert deployed == ids and out["result"]["success_count"] == 4


def test_a_small_repair_goes_ahead(session, ops_engine, setting):
    ids = [str(h.id) for h in _hosts(session, 2)]
    with patch.object(repair_api.repair, "start", lambda _db, _h: ("c", None)):
        out = repair_api.repair_package_managers(
            repair_api.RepairBody(host_ids=ids), session, ALICE
        )
    assert out["started"] == 2


def test_every_kind_is_registered_with_a_role():
    # pylint: disable-next=import-outside-toplevel
    from backend.services import fleet_four_eyes

    assert fleet_four_eyes.FLEET_KINDS >= {
        "pm_repair", "antivirus_deploy", "backup_equip", "smart_install",
        "clock_resync",
    }  # fmt: skip
    for kind in fleet_four_eyes.FLEET_KINDS:
        assert len(kind) <= 16  # the column's width
        # The rate-based hold's per-host requests carry their roles instead.
        role = four_eyes.KINDS[kind].role
        assert isinstance(role, str) or (kind == "host_command" and role is None)
