# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Disk sizes from every agent's shape, and the nearly-full warning
(2026-11-20).  Production: functionallyparanoid.com's root sat at 96-99 %
for days while every host's disk list had no sizes at all, until an update
ran out of room part-way."""

# pylint: disable=redefined-outer-name

import uuid

import pytest

from backend.api.handlers.custom_metric_handlers import handle_host_metrics
from backend.api.handlers.os_hardware_handlers import handle_hardware_update
from backend.persistence import models
from backend.services import disk_space
from backend.services.storage_sizes import device_sizes
from tests.services.test_backup_results import _host

GIB = 1024**3


# --- every agent's shape -----------------------------------------------------


def test_linux_lsblk_human_sizes_are_read():
    # Linux agents up to 3.14 send only lsblk's text: "8.7G".
    sizes = device_sizes({"name": "vda1", "size": "8.7G", "file_system": "ext4"})
    assert sizes["total"] == int(8.7 * GIB)
    assert sizes["used"] is None and sizes["available"] is None
    assert sizes["filesystem"] == "ext4"


def test_bsd_and_macos_bytes_are_read():
    sizes = device_sizes(
        {"capacity_bytes": 100, "used_bytes": 60, "available_bytes": 40,
         "file_system": "ufs", "size": "100B"}
    )  # fmt: skip
    assert sizes == {"total": 100, "used": 60, "available": 40, "filesystem": "ufs"}


def test_windows_size_and_free_space_are_read():
    sizes = device_sizes({"size": 1000, "free_space": 250, "file_system": "NTFS"})
    assert sizes == {"total": 1000, "used": 750, "available": 250, "filesystem": "NTFS"}


@pytest.mark.parametrize("bad", ["", "N/A", "lots", None, True, -5])
def test_an_unreadable_size_is_none_never_a_guess(bad):
    assert device_sizes({"size": bad})["total"] is None


def test_placeholder_filesystems_are_none():
    assert device_sizes({"file_system": "N/A"})["filesystem"] is None
    assert device_sizes({"file_system": "unknown"})["filesystem"] is None


# --- the fullest filesystem ----------------------------------------------------


def _fs(mount, total, available, fs="ext4", **extra):
    return {"mount_point": mount, "capacity_bytes": total,
            "available_bytes": available, "file_system": fs, **extra}  # fmt: skip


def test_the_fullest_fillable_filesystem_is_found():
    found = disk_space.fullest(
        [
            _fs("/", 100, 3),
            _fs("/data", 100, 50),
            _fs("/snap/core/1", 100, 0, fs="squashfs"),  # full by design
            _fs("/boot/efi", 100, 1, fs="vfat"),
            _fs("/mnt/nas", 100, 0, fs="nfs4"),  # someone else's disk
            {"name": "vda", "capacity_bytes": 100},  # not mounted
            {"error": "lsblk failed"},
        ]
    )
    assert found == {"mount": "/", "percent": 97.0, "available": 3}


def test_no_free_space_reported_is_none():
    assert disk_space.fullest([{"mount_point": "/", "size": "8.7G"}]) is None


# --- through the handlers -------------------------------------------------------


class _Conn:  # pylint: disable=too-few-public-methods
    def __init__(self, host_id):
        self.host_id = host_id
        self.hostname = "fp.example"


@pytest.mark.asyncio
async def test_a_disk_list_with_sizes_lands_and_warns(session):
    host = _host(session, fqdn="fp.example")
    await handle_hardware_update(
        session,
        _Conn(host.id),
        {
            "storage_devices": [
                _fs("/", 8 * GIB, GIB // 100, name="vda1"),
                _fs("/boot", GIB, GIB // 2, name="vda16"),
            ]
        },
    )
    rows = session.query(models.StorageDevice).filter_by(host_id=host.id).all()
    assert {r.mount_point: r.filesystem for r in rows} == {"/": "ext4", "/boot": "ext4"}
    assert all(r.total_size_bytes and r.available_size_bytes for r in rows)
    session.refresh(host)
    assert host.disk_fullest_mount == "/" and disk_space.nearly_full(host)
    assert disk_space.summary(session)["disk_hosts"][0]["fqdn"] == "fp.example"


@pytest.mark.asyncio
async def test_host_metrics_warn_without_a_license(session, monkeypatch):
    from backend.services import (  # pylint: disable=import-outside-toplevel
        host_metrics,
    )

    monkeypatch.setattr(host_metrics, "collecting", lambda: False)
    host = _host(session, fqdn="old-linux.example")
    await handle_host_metrics(
        session,
        _Conn(host.id),
        {"collected_at": "2026-11-20T17:39:52Z",
         "metrics": {disk_space.METRIC_KEY: 99.3}},
    )  # fmt: skip
    session.refresh(host)
    assert host.disk_used_percent == 99.3 and disk_space.nearly_full(host)
    assert disk_space.summary(session)["disk_nearly_full"] == 1


def test_a_healthy_disk_is_not_named(session):
    host = _host(session, fqdn="roomy.example")
    disk_space.record_from_metrics(
        session, host.id, {"metrics": {disk_space.METRIC_KEY: 33.0}}
    )
    session.commit()
    assert not disk_space.nearly_full(host)
    assert disk_space.summary(session) == {"disk_nearly_full": 0, "disk_hosts": []}


def test_an_unapproved_or_unknown_host_is_ignored(session):
    assert not disk_space.record_from_metrics(
        session, uuid.uuid4(), {"metrics": {disk_space.METRIC_KEY: 99.0}}
    )
    assert not disk_space.record_from_metrics(session, None, {"metrics": {}})


# --- the update floor (2026-12-01) ------------------------------------------------

MIB = disk_space.MIB
T480 = [  # OpenBSD's own layout: a 1 GB root, packages under /usr/local
    _fs("/", 986 * MIB, 280 * MIB, fs="ffs"),
    _fs("/usr", 246 * GIB, 213 * GIB, fs="ffs"),
    _fs("/var", 58 * GIB, 11 * GIB, fs="ffs"),
    _fs("/home", 127 * GIB, 69 * GIB, fs="ffs"),
]


def test_a_small_bsd_root_is_not_short_but_a_nearly_empty_one_is():
    assert disk_space.update_shortfall(T480) is None  # 280 MB >= 128 MB
    tight = [_fs("/", 986 * MIB, 60 * MIB, fs="ffs")] + T480[1:]
    assert disk_space.update_shortfall(tight) == {
        "mount": "/", "free": 60 * MIB, "need": disk_space.SPLIT_ROOT_FLOOR,
    }  # fmt: skip


def test_a_linux_root_holding_usr_needs_the_full_floor():
    # 79 % used: never "nearly full", but the agent refuses an update.
    linux = [_fs("/", 2 * GIB, 400 * MIB), _fs("/boot", GIB, 700 * MIB)]
    assert not disk_space.fullest(linux)["percent"] >= disk_space.WARN_PERCENT
    assert disk_space.update_shortfall(linux)["mount"] == "/"
    assert disk_space.update_shortfall(
        [_fs("/", 50 * GIB, 20 * GIB), _fs("/boot", GIB, 100 * MIB)]
    ) == {"mount": "/boot", "free": 100 * MIB, "need": disk_space.BOOT_FLOOR}


def test_windows_is_its_system_drive():
    short = disk_space.update_shortfall([_fs("C:\\", 64 * GIB, 300 * MIB, fs="NTFS")])
    assert short["mount"] == "C:" and short["need"] == disk_space.UPDATE_FLOOR


@pytest.mark.asyncio
async def test_a_host_updates_would_refuse_is_warned_on_and_then_cleared(session):
    host = _host(session, fqdn="tight.example")
    linux = [_fs("/", 2 * GIB, 400 * MIB, name="vda1")]
    await handle_hardware_update(session, _Conn(host.id), {"storage_devices": linux})
    session.refresh(host)
    assert not disk_space.nearly_full(host) and disk_space.update_blocked(host)
    shown = disk_space.view(host)["disk_update_short"]
    assert shown == {"mount": "/", "free": 400 * MIB, "need": disk_space.UPDATE_FLOOR}
    assert disk_space.summary(session)["disk_hosts"][0]["disk_update_blocked"]
    roomy = [_fs("/", 2 * GIB, GIB, name="vda1")]
    await handle_hardware_update(session, _Conn(host.id), {"storage_devices": roomy})
    session.refresh(host)
    assert not disk_space.update_blocked(host)
    assert disk_space.summary(session)["disk_nearly_full"] == 0


# --- an update the agent refused (ROADMAP 28.16) ------------------------------------

REFUSED = {
    "package_name": "systemd",
    "package_manager": "apt",
    "error": "Not enough disk space: / has 280 MB free ...",
    "reason": "disk_space",
    "disk_mount": "/",
    "disk_free": 280 * MIB,
    "disk_need": 512 * MIB,
}


@pytest.mark.asyncio
async def test_an_update_the_agent_refused_shows_on_the_host(session):
    # pylint: disable-next=import-outside-toplevel
    from backend.api.update_handlers import handle_update_apply_result

    host = _host(session, fqdn="refused.example")
    await handle_update_apply_result(
        session,
        _Conn(host.id),
        {"updated_packages": [], "failed_packages": [REFUSED]},
    )
    session.refresh(host)
    assert disk_space.update_blocked(host)
    assert disk_space.view(host)["disk_update_short"] == {
        "mount": "/", "free": 280 * MIB, "need": 512 * MIB,
    }  # fmt: skip
    assert disk_space.summary(session)["disk_hosts"][0]["fqdn"] == "refused.example"


def test_the_agents_floor_holds_until_the_disk_has_room(session):
    host = _host(session, fqdn="floor.example")
    # An agent whose floor is higher than this server's copy of it.
    refused = dict(REFUSED, disk_free=700 * MIB, disk_need=GIB)
    assert disk_space.record_refusal(session, host.id, [refused])
    disk_space.record_update_shortfall(host, [_fs("/", 8 * GIB, 800 * MIB)])
    assert disk_space.view(host)["disk_update_short"] == {
        "mount": "/", "free": 800 * MIB, "need": GIB,
    }  # fmt: skip
    disk_space.record_update_shortfall(host, [_fs("/", 8 * GIB, 2 * GIB)])
    assert not disk_space.update_blocked(host)


def test_a_windows_refusal_names_the_drive_as_the_disk_list_does(session):
    host = _host(session, fqdn="win.example")
    win = dict(REFUSED, disk_mount="C:\\")
    assert disk_space.record_refusal(session, host.id, [win])
    assert host.disk_update_short_mount == "C:"


@pytest.mark.parametrize(
    "failed",
    [
        [],
        [{"package_name": "x", "error": "dpkg failed"}],
        [dict(REFUSED, reason="other")],
        [dict(REFUSED, disk_mount="")],
        [dict(REFUSED, disk_free="lots")],
        [dict(REFUSED, disk_need=True)],
        [dict(REFUSED, disk_need=-1)],
        ["not a dict"],
    ],
)
def test_anything_else_is_not_a_disk_refusal(session, failed):
    host = _host(session, fqdn="other.example")
    assert not disk_space.record_refusal(session, host.id, failed)
    assert not disk_space.update_blocked(host)


def test_a_refusal_for_an_unknown_host_is_ignored(session):
    assert not disk_space.record_refusal(session, uuid.uuid4(), [REFUSED])
    assert not disk_space.record_refusal(session, None, [REFUSED])
