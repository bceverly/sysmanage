# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Equip on Windows excludes restate's process from Microsoft Defender's
real-time scanning (x13s, 2026-12-02): the server keeps what the agent did,
only the values it may send, and the Backup card shows it."""

import pytest

from backend.api import backups_equip as equip
from backend.services import backup_equip
from tests.services.test_backup_results import _setup
from tests.test_backups_api import MANAGER
from tests.test_backups_equip_api import (  # noqa: F401  pylint: disable=unused-import
    _equip_result,
    _needs_restate,
    sent,
)


def _equipped(session, **outcome):
    s = _setup(session)
    _needs_restate(s.host)
    command_id = equip.backup_equip(str(s.host.id), session, MANAGER)["command_id"]
    backup_equip.record_result(
        session, s.host.id, _equip_result(command_id, installed="3.6.0.0", **outcome)
    )
    return backup_equip.state(session, s.host.id)


@pytest.mark.asyncio
async def test_the_defender_exclusion_and_other_products_are_kept(
    session, sent
):  # noqa: F811
    state = _equipped(session, defender_exclusion="added", antivirus_exclusions=[
        {"product": "CrowdStrike Falcon Sensor", "status": "manual"},
        {"product": "Norton 360", "status": "not_supported"}])  # fmt: skip
    assert state["defender_exclusion"] == "added"
    assert state["antivirus_exclusions"] == [
        {"product": "CrowdStrike Falcon Sensor", "status": "manual"},
        {"product": "Norton 360", "status": "not_supported"},
    ]
    assert state["detail"] is None


@pytest.mark.asyncio
async def test_a_blocked_exclusion_keeps_why(session, sent):  # noqa: F811
    state = _equipped(session, defender_exclusion="blocked",
                      defender_exclusion_detail="tamper protection")  # fmt: skip
    assert (state["status"], state["defender_exclusion"]) == ("ok", "blocked")
    assert state["detail"] == "tamper protection"


@pytest.mark.asyncio
async def test_only_the_values_an_agent_may_send_are_kept(session, sent):  # noqa: F811
    state = _equipped(session, defender_exclusion="<script>", antivirus_exclusions=[
        {"product": "x", "status": "added"}, "junk", {"status": "manual"},
        *({"product": f"p{i}", "status": "manual"} for i in range(20))])  # fmt: skip
    assert state["defender_exclusion"] is None
    assert len(state["antivirus_exclusions"]) == backup_equip.MAX_PRODUCTS
    assert all(p["product"].startswith("p") for p in state["antivirus_exclusions"])


@pytest.mark.asyncio
async def test_an_older_agent_or_another_system_reports_nothing(
    session, sent
):  # noqa: F811
    state = _equipped(session)
    assert state["defender_exclusion"] is None
    assert state["antivirus_exclusions"] == []


@pytest.mark.asyncio
async def test_a_console_products_vendor_and_path_are_kept(session, sent):  # noqa: F811
    state = _equipped(session, antivirus_exclusions=[
        {"product": "CrowdStrike Falcon", "status": "manual", "vendor": "crowdstrike",
         "exclude": "/usr/bin/restate"},
        {"product": "Sophos", "status": "manual", "vendor": "sophos",
         "exclude": "C:\\Program Files\\restate\\restate.exe"},
        {"product": "Acme", "status": "manual", "vendor": "acme",
         "exclude": "relative/restate"},
        {"product": "Odd", "status": "manual", "exclude": "/bin/x\n<script>"}])  # fmt: skip
    assert state["antivirus_exclusions"] == [
        {"product": "CrowdStrike Falcon", "status": "manual",
         "vendor": "crowdstrike", "exclude": "/usr/bin/restate"},
        {"product": "Sophos", "status": "manual", "vendor": "sophos",
         "exclude": "C:\\Program Files\\restate\\restate.exe"},
        {"product": "Acme", "status": "manual"},
        {"product": "Odd", "status": "manual"},
    ]  # fmt: skip
