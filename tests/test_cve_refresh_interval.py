# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The CVE refresh interval follows the threat model (2026-12-04).

What must hold:
  * targeted attackers, or exposure with regulated data or little appetite for
    risk: 4 hours; exposure or regulated data alone: 12; else 24;
  * an air-gapped estate, or no threat model, stays at 24;
  * the server follows its most demanding tenant;
  * an interval picked by hand is never changed;
  * an automatic interval moves the next refresh with it.
"""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from backend.vulnerability import cve_refresh_interval as interval

PROD = {  # production's threat model, 2026-12-04
    "air_gapped": False, "cui": True, "internet_exposed": True, "targeted": True,
    "regulated": True, "low_risk_tolerance": False,
}  # fmt: skip


def test_the_interval_for_each_kind_of_estate():
    assert interval.interval_for(PROD) == (4, "targeted")
    exposed_pci = {"internet_exposed": True, "pci": True}
    assert interval.interval_for(exposed_pci) == (4, "exposed_demanding")
    assert interval.interval_for({"internet_exposed": True}) == (12, "exposed")
    assert interval.interval_for({"phi": True}) == (12, "regulated")
    assert interval.interval_for({"multi_admin": True}) == (24, "default")


def test_air_gapped_or_no_model_stays_daily():
    assert interval.interval_for({"air_gapped": True, "targeted": True}) == (
        24,
        "default",
    )
    assert interval.interval_for(None) == (24, "no_model")
    assert interval.most_demanding([None, None]) == (24, "no_model")


def test_the_most_demanding_tenant_decides():
    homelab = {"multi_admin": False}
    assert interval.most_demanding([homelab, None, {"internet_exposed": True}]) == (
        12,
        "exposed",
    )
    assert interval.most_demanding([homelab, PROD]) == (4, "targeted")


def _row(**over):
    row = SimpleNamespace(
        interval_automatic=True, refresh_interval_hours=24,
        last_refresh_at=datetime(2026, 12, 4, 13, 20), next_refresh_at=datetime(2026, 12, 5, 13, 20),
    )  # fmt: skip
    row.__dict__.update(over)
    return row


def test_an_automatic_interval_follows_and_moves_the_next_refresh():
    row = _row()
    with patch.object(interval, "recommended", return_value=(4, "targeted")):
        assert interval.apply_automatic(row) == 4
        assert interval.apply_automatic(row) is None  # already right
    assert row.refresh_interval_hours == 4
    assert row.next_refresh_at == datetime(2026, 12, 4, 17, 20)


def test_a_picked_interval_is_never_changed():
    row = _row(interval_automatic=False, refresh_interval_hours=1)
    with patch.object(interval, "recommended", return_value=(4, "targeted")):
        assert interval.apply_automatic(row) is None
    assert row.refresh_interval_hours == 1
