# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The restate and restate-proxy each agent reports (2026-12-04): recorded on
the host and its policies, so the Backups pages follow an upgrade without
the host being reconfigured; a changed restate re-sends the job files."""

# pylint: disable=redefined-outer-name

from backend.services import backup_views
from backend.services import restate_versions
from backend.websocket import heartbeat_batch
from tests.services.test_backup_results import _setup


def _report(session, host, restate, proxy=None):
    changed = restate_versions.note_reported(
        session, host, {"restate": restate, "restate_proxy": proxy}
    )
    session.flush()
    return changed


def test_a_report_is_recorded_on_the_host_and_its_policy(session):
    s = _setup(session)
    assert _report(session, s.host, "4.1.0.5") is True
    assert s.host.restate_version == "4.1.0.5"
    assert s.host.restate_proxy_version is None
    assert s.policy.restate_version == "4.1.0.5"
    assert s.policy.config_version == 1  # first seen: nothing to re-send


def test_an_upgrade_re_sends_the_job_files(session):
    s = _setup(session)
    _report(session, s.host, "4.1.0.4")
    _report(session, s.host, "4.1.0.5")
    assert s.policy.restate_version == "4.1.0.5"
    assert s.policy.config_version == 2


def test_the_storage_host_reports_for_every_policy_on_its_target(session):
    s = _setup(session)
    _report(session, s.nas, "4.1.0.4", "4.1.0.4")
    assert s.nas.restate_proxy_version == "4.1.0.4"
    assert s.policy.storage_restate_version == "4.1.0.4"
    assert s.policy.restate_version is None  # the backed-up host's, not nas's
    view = backup_views.target_dict(s.target, session)
    assert view["storage_restate_proxy_version"] == "4.1.0.4"


def test_the_same_report_again_changes_nothing(session):
    s = _setup(session)
    _report(session, s.host, "4.1.0.5")
    assert _report(session, s.host, "4.1.0.5") is False


def test_an_older_agent_which_does_not_report_changes_nothing(session):
    s = _setup(session)
    s.host.restate_version = "4.1.0.4"
    assert restate_versions.note_reported(session, s.host, None) is False
    assert s.host.restate_version == "4.1.0.4"


def test_restate_removed_clears_the_host_but_not_the_policy_history(session):
    s = _setup(session)
    _report(session, s.host, "4.1.0.4")
    _report(session, s.host, None)
    assert s.host.restate_version is None
    assert s.policy.restate_version == "4.1.0.4"


def test_odd_values_are_ignored_and_long_ones_cut(session):
    s = _setup(session)
    _report(session, s.host, 41, "x" * 100)
    assert s.host.restate_version is None
    assert s.host.restate_proxy_version == "x" * 64


def test_the_hosts_table_shows_what_the_agent_reported(session):
    s = _setup(session)
    _report(session, s.nas, "4.1.0.5", "4.1.0.5")
    row = backup_views.host_status(session, s.nas)
    assert row["restate_version"] == "4.1.0.5"
    assert row["restate_proxy_version"] == "4.1.0.5"


def test_a_new_version_is_never_lost_to_heartbeat_batching():
    """A heartbeat whose only change is restate's version takes the full
    path, which records it."""
    before = {"agent_version": "1", "backup_tools": {"restate": "4.1.0.4"}}
    after = {"agent_version": "1", "backup_tools": {"restate": "4.1.0.5"}}
    assert heartbeat_batch.fingerprint(before) != heartbeat_batch.fingerprint(after)
    assert heartbeat_batch.fingerprint(after) == heartbeat_batch.fingerprint(
        dict(after)
    )
