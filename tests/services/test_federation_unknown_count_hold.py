# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A federation command aimed at every host at a site that never reported
how many hosts it has is held for four-eyes approval, never counted as 0
(ROADMAP 28.5, Bryan's decision of 2026-12-18)."""

import pytest

from backend.persistence import models
from backend.services import federation_dispatch_service as dispatch
from backend.services import fleet_four_eyes, fleet_rate_hold
from tests.services.test_fleet_four_eyes import (  # noqa: F401  pylint: disable=unused-import
    ops_engine,
    setting,
)


def _site(session, **extra):
    site = models.FederationSite(
        name="west", url="https://west.example.com", status="enrolled", **extra
    )
    session.add(site)
    session.commit()
    return site


@pytest.fixture
def in_request():
    ctx = fleet_rate_hold.RequestContext(
        method="POST", path="/x", query="", body=b"{}", authorization="Bearer alice"
    )
    token = fleet_rate_hold.bind(ctx)
    yield ctx
    fleet_rate_hold.unbind(token)


def test_a_site_that_never_reported_has_no_count(session):
    site = _site(session)
    assert dispatch.site_host_count(session, site) is None
    # A failed sync attempt sets last_sync_at but reports no count.
    site.last_sync_at = fleet_rate_hold._now()
    assert dispatch.site_host_count(session, site) is None


def test_a_metadata_report_or_a_rollup_makes_the_count_known(session):
    reported = _site(session, host_count=0, last_metadata_at=fleet_rate_hold._now())
    assert dispatch.site_host_count(session, reported) == 0
    rolled = models.FederationSite(
        name="north", url="https://north.example.com", status="enrolled", host_count=7
    )
    session.add(rolled)
    session.flush()
    session.add(models.FederationHostRollup(site_id=rolled.id, host_count=7,
                                            active_count=7))  # fmt: skip
    session.commit()
    assert dispatch.site_host_count(session, rolled) == 7


def test_every_host_at_a_never_synced_site_is_held(
    session, ops_engine, setting, in_request
):
    site = _site(session)
    with pytest.raises(fleet_rate_hold.RateHeld) as raised:
        dispatch.dispatch_command(session, command_type="reboot_system",
                                  target_site_id=site.id)  # fmt: skip
    assert raised.value.hosts is None and raised.value.whole


def test_a_never_synced_site_is_not_held_with_four_eyes_off(
    session, ops_engine, setting, in_request
):
    setting[fleet_four_eyes.SETTING] = False
    site = _site(session)
    cmd = dispatch.dispatch_command(session, command_type="reboot_system",
                                    target_site_id=site.id)  # fmt: skip
    assert cmd.id is not None


def test_a_site_that_reported_few_hosts_goes_ahead(
    session, ops_engine, setting, in_request
):
    site = _site(session, host_count=2, last_metadata_at=fleet_rate_hold._now())
    cmd = dispatch.dispatch_command(session, command_type="reboot_system",
                                    target_site_id=site.id)  # fmt: skip
    assert cmd.id is not None


def test_the_held_answer_says_the_count_is_not_known():
    message = fleet_rate_hold._held_message(None, True)
    assert "has not yet reported how many hosts" in message
