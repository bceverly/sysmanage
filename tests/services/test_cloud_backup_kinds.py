# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""More of iCloud (27.5): an account gains Drive, Contacts, Calendars and
Notes, each on its own; every secret stays in OpenBAO and reaches only the
run of the kind that uses it, once; results land on the kind, never on
Photos; Drive's 30-day sign-in reads "Needs sign-in" before and after it
runs out; Notes exported on a Mac go to that Mac, never the storage host
(Notes from iCloud: test_cloud_backup_notes_cloud)."""

# pylint: disable=redefined-outer-name,unused-argument

import json
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.api import cloud_backup as api
from backend.api import cloud_backup_kinds as kinds_api
from backend.persistence import models
from backend.services import cloud_backup_jobs as cloud
from backend.services import cloud_backup_kind_tick as kind_tick
from backend.services import cloud_backup_kinds as kinds
from backend.services import cloud_backup_results as results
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

APP_PASSWORD = "abcd-efgh-ijkl-mnop"  # nosec B105  # a test value


def _refused(call) -> int:
    with pytest.raises(HTTPException) as caught:
        call()
    return caught.value.status_code


def _account(
    session, password=PASSWORD, app_password=APP_PASSWORD, apple="me@example.com"
):
    body = api.AccountCreate(
        apple_id=apple, display_name="Me", password=password, app_password=app_password
    )
    made = api.cloud_account_create(body, session, MANAGER)
    return session.query(models.CloudBackupAccount).filter_by(id=made["id"]).one()


def _on(session, account, kind, **settings):
    body = kinds_api.KindSettings(**settings)
    return kinds_api.cloud_kind_set(str(account.id), kind, body, session, MANAGER)


def _mac(session, fqdn="macbookair.lab"):
    caps = json.dumps(
        {"capabilities": ["cloud_notes"], "commands": ["cloud_notes_export"]}
    )
    return _host(session, fqdn=fqdn, caps=caps, platform="macOS")


def _result(session, host_id, run, status="ok", **extra):
    answer = results.record_result(
        session, host_id, {"run_id": str(run.id), "status": status, **extra}
    )
    session.commit()
    return answer


# --- accounts and the app-specific password ---------------------------------------


def test_the_app_password_is_only_in_openbao(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    with patch.object(api.AuditService, "log") as audit:
        account = _account(session)
    assert vault.store[account.app_password_ref] == APP_PASSWORD
    row = {c.name: getattr(account, c.name) for c in account.__table__.columns}
    assert APP_PASSWORD not in json.dumps(row, default=str)
    assert APP_PASSWORD not in json.dumps(audit.call_args.kwargs, default=str)
    shown = views.account_dict(session, account)
    assert APP_PASSWORD not in json.dumps(shown)
    assert shown["app_password_set"] is True
    assert shown["kinds"] == {k: None for k in kinds.KINDS}


def test_an_account_needs_one_password_or_the_other(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    body = api.AccountCreate(apple_id="x@example.com", display_name="X")
    assert _refused(lambda: api.cloud_account_create(body, session, MANAGER)) == 422
    only_app = _account(session, password=None)
    assert only_app.password_ref is None and only_app.app_password_ref
    # Photos and Drive need the Apple ID password: refused plainly.
    assert (
        _refused(lambda: api.cloud_account_connect(str(only_app.id), session, MANAGER))
        == 409
    )
    _on(session, only_app, "drive")
    assert _refused(lambda: kinds_api.cloud_kind_connect(
        str(only_app.id), "drive", session, MANAGER)) == 409  # fmt: skip


def test_a_new_app_password_replaces_the_old(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    account = _account(session)
    old = account.app_password_ref
    body = api.AccountUpdate(display_name="Me", app_password="wxyz-wxyz-wxyz-wxyz")
    api.cloud_account_update(str(account.id), body, session, MANAGER)
    assert account.app_password_ref != old and old in vault.deleted


# --- kinds on and off -------------------------------------------------------------


def test_kinds_turn_on_separately_and_belong_to_the_apple_id(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    account = _account(session)
    shown = _on(session, account, "contacts", interval_hours=12)
    assert shown["kinds"]["contacts"]["interval_hours"] == 12
    assert shown["kinds"]["drive"] is None
    assert shown["kinds"]["contacts"]["directory"] == "contacts"
    # Another library of the same Apple ID cannot turn Contacts on again.
    other = api.AccountCreate(apple_id="ME@example.com", display_name="Shared",
                              password=PASSWORD, library="SharedSync-1")  # fmt: skip
    made = api.cloud_account_create(other, session, MANAGER)
    second = session.query(models.CloudBackupAccount).filter_by(id=made["id"]).one()
    assert _refused(lambda: _on(session, second, "contacts")) == 409
    assert _refused(lambda: _on(session, account, "photos-not-a-kind")) == 404
    off = kinds_api.cloud_kind_off(str(account.id), "contacts", session, MANAGER)
    assert off["kinds"]["contacts"] is None


def test_notes_from_a_mac_need_a_mac(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    account = _account(session)
    assert _refused(lambda: _on(session, account, "notes", notes_source="mac")) == 422
    assert _refused(lambda: _on(session, account, "notes",
                                export_host_id=str(s.nas.id))) == 422  # fmt: skip
    mac = _mac(session)
    shown = _on(session, account, "notes", export_host_id=str(mac.id))
    assert shown["kinds"]["notes"]["export_host"] == "macbookair.lab"
    assert shown["kinds"]["notes"]["notes_source"] == "mac"
    run = kinds_api.cloud_kind_connect(str(account.id), "notes", session, MANAGER)
    host, command, parameters = sent[-1]
    assert host == str(mac.id) and command == "cloud_notes_export"
    assert parameters["action"] == "check" and "storage_path" not in parameters
    assert run["kind"] == "notes"
    overview = views.overview(session)
    assert overview["notes_macs"][0]["supported"] is True


# --- jobs and secrets -------------------------------------------------------------


def test_drive_connect_sends_names_only_and_a_new_key(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    account = _account(session)
    _on(session, account, "drive")
    kinds_api.cloud_kind_connect(str(account.id), "drive", session, MANAGER)
    host, command, parameters = sent[-1]
    assert host == str(s.nas.id) and command == "cloud_drive_run"
    assert parameters["action"] == "connect" and parameters["kind"] == "drive"
    assert parameters["storage_path"] == "/srv/backups/restate"
    text = json.dumps(parameters)
    assert PASSWORD not in text and APP_PASSWORD not in text
    row = kinds.kind_row(session, account.id, "drive")
    key = vault.store[row.secret_ref]
    assert len(key) == 64 and key not in text
    # A second Connect while the first runs is refused; Photos is not blocked.
    assert _refused(lambda: kinds_api.cloud_kind_connect(
        str(account.id), "drive", session, MANAGER)) == 409  # fmt: skip
    assert not cloud.pending(session, account_id=account.id)


def test_each_run_gets_only_its_own_secrets_once(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    account = _account(session)
    _on(session, account, "drive")
    _on(session, account, "calendars")
    connect = kinds.queue_kind_run(
        session, account, kinds.kind_row(session, account.id, "drive"), "connect", "t"
    )
    check = kinds.queue_kind_run(
        session, account, kinds.kind_row(session, account.id, "calendars"), "check", "t"
    )
    session.commit()
    nas = str(s.nas.id)
    assert secrets.release_secret(session, nas, connect.id, "password") == PASSWORD
    assert len(secrets.release_secret(session, nas, connect.id, "drive_key")) == 64
    with pytest.raises(secrets.SecretRefused):  # once only
        secrets.release_secret(session, nas, connect.id, "drive_key")
    with pytest.raises(secrets.SecretRefused):  # not Drive's
        secrets.release_secret(session, nas, connect.id, "app_password")
    with pytest.raises(secrets.SecretRefused):  # vdirsyncer never gets the Apple ID's
        secrets.release_secret(session, nas, check.id, "password")
    assert (
        secrets.release_secret(session, nas, check.id, "app_password") == APP_PASSWORD
    )
    with pytest.raises(secrets.SecretRefused):  # not another host's
        secrets.release_secret(session, str(s.host.id), check.id, "app_password")


def test_a_drive_download_gets_only_the_key(session, sent, vault):
    assert kinds.allowed_secrets("drive", "download") == ("drive_key",)
    assert kinds.allowed_secrets("notes", "export") == ()
    assert kinds.allowed_secrets(None, "download") == ("password",)


# --- results ----------------------------------------------------------------------


def test_results_land_on_the_kind_never_on_photos(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    account = _account(session)
    _on(session, account, "drive")
    row = kinds.kind_row(session, account.id, "drive")
    run = kinds.queue_kind_run(session, account, row, "connect", "t")
    _result(session, s.nas.id, run)
    assert row.state == "ok" and row.session_created_at is not None
    assert account.state == cloud.STATE_NEW and account.session_created_at is None
    download = kinds.queue_kind_run(session, account, row, "download", "t")
    _result(session, s.nas.id, download, downloaded=3, items_local=10,
            bytes_local=2048, details={"skipped_shared": 1})  # fmt: skip
    shown = views.account_dict(session, account)["kinds"]["drive"]
    assert shown["status"] == "ok" and shown["items_local"] == 10
    assert shown["details"] == {"skipped_shared": 1}
    again = kinds.queue_kind_run(session, account, row, "download", "t")
    _result(session, s.nas.id, again, status="needs_sign_in", message="expired")
    assert (
        views.account_dict(session, account)["kinds"]["drive"]["status"]
        == "needs_sign_in"
    )
    assert account.state == cloud.STATE_NEW


def test_a_run_with_no_progress_keeps_its_real_duration(session, sent, vault):
    """A run that sent no progress started ``duration`` seconds before its
    result, not at it (production's Drive runs all read 0 s, 2026-12-04)."""
    s = _setup(session)
    _enabled(session, s)
    account = _account(session)
    _on(session, account, "drive")
    row = kinds.kind_row(session, account.id, "drive")
    run = kinds.queue_kind_run(session, account, row, "download", "t")
    _result(session, s.nas.id, run, downloaded=3, duration=14)
    assert (run.finished_at - run.started_at).total_seconds() == 14


def test_enable_records_the_other_tools(session, sent):
    s = _setup(session)
    api.cloud_enable(session, MANAGER)
    run = session.query(models.CloudBackupRun).one()
    with patch("backend.services.agent_capability_service.request_refresh"):
        _result(session, s.nas.id, run, tool_version="1.33.0",
                tools={"rclone": {"version": "1.76.0", "method": "binary"},
                       "vdirsyncer": {"reason": "no_python", "message": "x"},
                       "pyicloud": {"version": "2026.11.2", "method": "venv"}})  # fmt: skip
    overview = views.overview(session)
    assert overview["tools"]["rclone"]["version"] == "1.76.0"
    assert overview["tools"]["vdirsyncer"]["reason"] == "no_python"
    assert overview["tools"]["pyicloud"]["version"] == "2026.11.2"


# --- the schedule -----------------------------------------------------------------


def test_due_kinds_start_and_notes_take_no_slot(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    account = _account(session)
    mac = _mac(session)
    for kind in ("contacts", "calendars"):
        _on(session, account, kind)
    _on(session, account, "notes", export_host_id=str(mac.id))
    _on(session, account, "drive")  # never signed in: not started
    now = datetime(2026, 12, 1, 3, 0)
    started = tick.start_due(session, s.target, s.nas, now)
    commands = [(host, command) for host, command, _p in sent]
    assert (str(s.nas.id), "cloud_dav_run") in commands
    assert (str(mac.id), "cloud_notes_export") in commands
    assert not any(command == "cloud_drive_run" for _h, command in commands)
    # max_concurrent is 2: both DAV runs; Notes runs beside them.
    assert started == 2
    notes = [p for _h, c, p in sent if c == "cloud_notes_export"][0]
    assert notes["action"] == "export"


def test_drive_sign_in_reads_needs_sign_in_before_and_after_it_lapses(
    session, sent, vault
):
    s = _setup(session)
    _enabled(session, s)
    account = _account(session)
    _on(session, account, "drive")
    row = kinds.kind_row(session, account.id, "drive")
    signed = datetime(2026, 11, 1)
    row.session_created_at, row.state = signed, "ok"
    early = signed + timedelta(days=10)
    assert kind_tick.due(session, account, row, early)
    soon = signed + timedelta(days=26)
    assert kind_views_status(session, account, row, soon) == "needs_sign_in"
    with patch.object(kind_tick, "_email_drive", return_value=False):
        assert kind_tick.warn_drive(session, account, row, soon)
        assert not kind_tick.warn_drive(session, account, row, soon)  # once
    lapsed = signed + timedelta(days=31)
    assert kind_tick.lapse_drive(row, lapsed)
    assert row.state == "needs_sign_in" and not kind_tick.due(
        session, account, row, lapsed
    )


def kind_views_status(session, account, row, now):
    from backend.services import cloud_backup_kind_views as kind_views  # noqa: PLC0415

    return kind_views.status_of(row, None, None, now)


def test_run_now_refuses_what_cannot_run(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    account = _account(session, app_password=None)
    _on(session, account, "contacts")
    assert _refused(lambda: kinds_api.cloud_kind_run_now(
        str(account.id), "contacts", session, MANAGER)) == 409  # fmt: skip


def test_deleting_the_account_forgets_every_secret(session, sent, vault):
    s = _setup(session)
    _enabled(session, s)
    account = _account(session)
    _on(session, account, "drive")
    kinds_api.cloud_kind_connect(str(account.id), "drive", session, MANAGER)
    key = kinds.kind_row(session, account.id, "drive").secret_ref
    app = account.app_password_ref
    api.cloud_account_delete(str(account.id), session, MANAGER)
    assert key in vault.deleted and app in vault.deleted
    assert session.query(models.CloudBackupKind).count() == 0


def test_sign_ins_and_checks_pass_a_closed_window():
    for command in ("cloud_drive_run", "cloud_dav_run", "cloud_notes_export"):
        assert command in windows.WINDOW_GATED_COMMANDS
        sign_in = json.dumps({"data": {"command_type": command,
                                       "parameters": {"action": "check"}}})  # fmt: skip
        assert not windows.is_window_gated("command", sign_in)
        run = json.dumps({"data": {"command_type": command,
                                   "parameters": {"action": "download"}}})  # fmt: skip
        assert windows.is_window_gated("command", run)


def test_an_unknown_run_id_is_never_answered(session, sent, vault):
    s = _setup(session)
    with pytest.raises(secrets.SecretRefused):
        secrets.release_secret(session, str(s.nas.id), uuid.uuid4(), "app_password")
