# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Notes from iCloud itself (27.5): the default source for Notes, run on
the storage host by pyicloud (reads only) into ``icloud-<id>/notes``; it
gets the Apple ID password once per run and nothing else; it takes a
download slot like Drive; "Needs sign-in" is the account's own and ends
with Photos' Connect; a Mac stays the fallback and switching either way
starts the check again."""

# pylint: disable=redefined-outer-name,unused-argument

import json
from datetime import datetime

import pytest

from backend.api import cloud_backup_kinds as kinds_api
from backend.services import cloud_backup_jobs as cloud
from backend.services import cloud_backup_kind_tick as kind_tick
from backend.services import cloud_backup_kind_views as kind_views
from backend.services import cloud_backup_kinds as kinds
from backend.services import cloud_backup_secrets as secrets
from backend.services import cloud_backup_tick as tick
from backend.services import cloud_backup_views as views
from backend.services import maintenance_command_classes as windows
from tests.services.test_backup_results import (  # noqa: F401  # pylint: disable=unused-import
    _host,
    _setup,
    sent,
)
from tests.services.test_cloud_backup import (  # noqa: F401  # pylint: disable=unused-import
    MANAGER,
    PASSWORD,
    _enabled,
    online,
    vault,
)
from tests.services.test_cloud_backup_kinds import _account, _mac, _on, _result


def _notes(session, s, **settings):
    _enabled(session, s)
    account = _account(session)
    shown = _on(session, account, "notes", **settings)
    return account, kinds.kind_row(session, account.id, "notes"), shown


def test_notes_come_from_icloud_by_default(session, sent, vault):
    s = _setup(session)
    account, row, shown = _notes(session, s)
    notes = shown["kinds"]["notes"]
    assert notes["notes_source"] == "cloud" and notes["directory"] == "notes"
    assert notes["export_host"] is None and notes["ready"] is True
    run = kinds_api.cloud_kind_connect(str(account.id), "notes", session, MANAGER)
    host, command, parameters = sent[-1]
    assert host == str(s.nas.id) and command == "cloud_notes_run"
    assert parameters["action"] == "check" and parameters["kind"] == "notes"
    assert parameters["storage_path"] == s.target.storage_path
    assert PASSWORD not in json.dumps(parameters)
    assert run["kind"] == "notes"
    assert kinds.actions_for(row) == ("check", "download")
    assert kinds.scheduled_action(row) == "download"


def test_a_notes_run_gets_the_apple_id_password_once_and_nothing_else(
    session, sent, vault
):
    s = _setup(session)
    account, row, _shown = _notes(session, s)
    run = kinds.queue_kind_run(session, account, row, "download", "t")
    session.commit()
    nas = str(s.nas.id)
    for other in ("app_password", "drive_key"):
        with pytest.raises(secrets.SecretRefused):
            secrets.release_secret(session, nas, run.id, other)
    assert secrets.release_secret(session, nas, run.id, "password") == PASSWORD
    with pytest.raises(secrets.SecretRefused):  # once only
        secrets.release_secret(session, nas, run.id, "password")
    assert kinds.allowed_secrets("notes", "download", in_cloud=True) == ("password",)
    assert kinds.allowed_secrets("notes", "export") == ()


def test_notes_from_icloud_need_the_apple_id_password(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    account = _account(session, password=None)
    _on(session, account, "notes")
    row = kinds.kind_row(session, account.id, "notes")
    assert kind_tick.ready(account, row) is False
    with pytest.raises(cloud.CloudBackupRefused):
        kinds.queue_kind_run(session, account, row, "check", "t")
    assert kinds_api._not_ready(account, row) == (  # pylint: disable=protected-access
        "Add the Apple ID password to this account first"
    )


def test_notes_from_icloud_take_a_download_slot(session, sent, vault):
    s = _setup(session)
    account, _row, _shown = _notes(session, s)
    for kind in ("contacts", "calendars"):
        _on(session, account, kind)
    started = tick.start_due(session, s.target, s.nas, datetime(2026, 12, 2, 3, 0))
    commands = [command for _host_id, command, _p in sent]
    # max_concurrent is 2: Notes from iCloud waits its turn on the storage host.
    assert started == 2 and commands.count("cloud_notes_run") <= 1
    assert len([c for c in commands if c in ("cloud_dav_run", "cloud_notes_run")]) == 2


def test_needs_sign_in_ends_with_the_accounts_connect(session, sent, vault):
    s = _setup(session)
    account, row, _shown = _notes(session, s)
    run = kinds.queue_kind_run(session, account, row, "download", "t")
    _result(session, s.nas.id, run, status="needs_sign_in",
            reason="session_expired", message="Apple wants a new sign-in")  # fmt: skip
    shown = views.account_dict(session, account)["kinds"]["notes"]
    assert shown["status"] == "needs_sign_in" and shown["ready"] is False
    connect = cloud.queue_account_run(session, account, cloud.CONNECT, "t")
    _result(session, s.nas.id, connect)
    shown = views.account_dict(session, account)["kinds"]["notes"]
    assert shown["status"] == "new" and shown["ready"] is True
    assert account.state == cloud.STATE_OK


def test_advanced_data_protection_fails_with_its_reason(session, sent, vault):
    s = _setup(session)
    account, row, _shown = _notes(session, s)
    run = kinds.queue_kind_run(session, account, row, "check", "t")
    _result(session, s.nas.id, run, status="failed",
            reason="advanced_data_protection", message="ADP is on")  # fmt: skip
    shown = views.account_dict(session, account)["kinds"]["notes"]
    assert shown["status"] == "failed"
    assert shown["last_run"]["reason"] == "advanced_data_protection"


def test_a_good_download_counts_and_says_what_was_left_out(session, sent, vault):
    s = _setup(session)
    account, row, _shown = _notes(session, s)
    run = kinds.queue_kind_run(session, account, row, "download", "t")
    _result(session, s.nas.id, run, downloaded=4, items_local=9, bytes_local=4096,
            details={"notes": 4, "locked": 1, "unreadable": 0})  # fmt: skip
    shown = views.account_dict(session, account)["kinds"]["notes"]
    assert shown["status"] == "ok" and shown["items_local"] == 9
    assert shown["details"] == {"notes": 4, "locked": 1, "unreadable": 0}


def test_switching_between_icloud_and_a_mac_starts_the_check_again(
    session, sent, vault
):
    s = _setup(session)
    account, row, _shown = _notes(session, s)
    row.state = cloud.STATE_OK
    mac = _mac(session)
    shown = _on(session, account, "notes", notes_source="mac",
                export_host_id=str(mac.id))  # fmt: skip
    assert shown["kinds"]["notes"]["notes_source"] == "mac"
    assert shown["kinds"]["notes"]["status"] == "new"
    assert shown["kinds"]["notes"]["directory"] is None
    row.state = cloud.STATE_OK
    shown = _on(session, account, "notes", notes_source="cloud",
                export_host_id=str(mac.id))  # fmt: skip
    assert shown["kinds"]["notes"]["notes_source"] == "cloud"
    assert shown["kinds"]["notes"]["status"] == "new"
    with pytest.raises(cloud.CloudBackupRefused):
        kinds.upsert(session, account, "notes", {"notes_source": "elsewhere"}, "t")


def test_the_storage_host_reports_whether_it_can_bring_notes(session, sent, vault):
    s = _setup(session)
    _notes(session, s)
    support = views.overview(session)["kind_support"]
    assert set(support) == {"drive", "dav", "notes"}
    caps = json.dumps({"capabilities": ["cloud_notes_icloud"],
                       "unavailable": {"cloud_notes_icloud": "missing_tool"},
                       "commands": []})  # fmt: skip
    report = json.loads(caps)
    assert kind_views._reason(  # pylint: disable=protected-access
        report, "cloud_notes_run"
    ) == {"supported": False, "reason": "missing_tool"}


def test_a_notes_download_waits_for_the_window_and_a_check_does_not():
    assert "cloud_notes_run" in windows.WINDOW_GATED_COMMANDS
    check = json.dumps({"data": {"command_type": "cloud_notes_run",
                                 "parameters": {"action": "check"}}})  # fmt: skip
    assert not windows.is_window_gated("command", check)
    download = json.dumps({"data": {"command_type": "cloud_notes_run",
                                    "parameters": {"action": "download"}}})  # fmt: skip
    assert windows.is_window_gated("command", download)


def test_photos_and_accounts_are_untouched_by_notes(session, sent, vault):
    s = _setup(session)
    account, row, _shown = _notes(session, s)
    run = kinds.queue_kind_run(session, account, row, "download", "t")
    _result(session, s.nas.id, run, status="failed", reason="apple_busy",
            message="busy")  # fmt: skip
    assert account.state == cloud.STATE_NEW
