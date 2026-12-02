# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Where an account's notes come from (ROADMAP 27.5), without a database:
from iCloud itself unless a Mac is named; each source has its own command,
actions, secret and place; the API takes only the two sources."""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from backend.api import cloud_backup_kinds as kinds_api
from backend.services import cloud_backup_kinds as kinds
from backend.websocket.messages import CommandType


def _row(kind="notes", mac=None):
    return SimpleNamespace(kind=kind, export_host_id=mac)


def test_no_mac_means_icloud():
    cloud_row, mac_row = _row(), _row(mac="0b6f5d0e-0000-4000-8000-000000000001")
    assert kinds.notes_in_cloud(cloud_row) and not kinds.notes_on_mac(cloud_row)
    assert kinds.notes_on_mac(mac_row) and not kinds.notes_in_cloud(mac_row)
    assert kinds.notes_source(cloud_row) == "cloud"
    assert kinds.notes_source(mac_row) == "mac"
    assert kinds.notes_source(_row("drive")) is None
    assert not kinds.notes_in_cloud(None) and not kinds.notes_in_cloud(_row("drive"))


def test_each_source_has_its_own_command_actions_and_place():
    cloud_row, mac_row = _row(), _row(mac="m")
    assert kinds.command_for(cloud_row) == CommandType.CLOUD_NOTES_RUN
    assert kinds.command_for(mac_row) == CommandType.CLOUD_NOTES_EXPORT
    assert kinds.command_for(_row("drive")) == CommandType.CLOUD_DRIVE_RUN
    assert kinds.actions_for(cloud_row) == ("check", "download")
    assert kinds.actions_for(mac_row) == ("check", "export")
    assert kinds.scheduled_action(cloud_row) == "download"
    assert kinds.scheduled_action(mac_row) == "export"
    assert kinds.directory_of(cloud_row) == "notes"
    assert kinds.directory_of(mac_row) is None
    assert kinds.directory_of(_row("contacts")) == "contacts"


def test_only_notes_from_icloud_get_the_apple_id_password():
    assert kinds.allowed_secrets("notes", "download", in_cloud=True) == ("password",)
    assert kinds.allowed_secrets("notes", "check", in_cloud=True) == ("password",)
    assert kinds.allowed_secrets("notes", "export", in_cloud=False) == ()
    assert kinds.allowed_secrets("contacts", "download", in_cloud=True) == (
        "app_password",
    )


def test_the_api_takes_the_two_sources_only():
    assert kinds_api.KindSettings(notes_source="cloud").notes_source == "cloud"
    assert kinds_api.KindSettings(notes_source="mac").notes_source == "mac"
    assert kinds_api.KindSettings().notes_source is None
    for bad in ("Cloud", "phone", "", "mac; drop"):
        with pytest.raises(ValidationError):
            kinds_api.KindSettings(notes_source=bad)
