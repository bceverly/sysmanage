# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The facts behind the /boot-filling and boot-path alerts (ROADMAP 27.8 S4)."""

import uuid
from datetime import datetime, timedelta

from backend.persistence import models
from backend.services import kernel_hygiene_health as khh

T0 = datetime(2026, 12, 1, 12, 0, 0)
MIB = 1024 * 1024


def _host(db):
    host = models.Host(id=uuid.uuid4(), fqdn="t14.lab", active=True, status="up",
                       approval_status="approved")  # fmt: skip
    db.add(host)
    db.commit()
    return host


def _disk(db, host, mount, total, used, free):
    db.add(models.StorageDevice(host_id=host.id, device_name=mount, mount_point=mount,
                                filesystem="ext4", total_size_bytes=total,
                                used_size_bytes=used, available_size_bytes=free,
                                last_updated=T0))  # fmt: skip
    db.commit()


def _run(db, host, status, at, mode="apply", error=None):
    db.add(models.PackageCleanupRun(host_id=host.id, mode=mode, status=status,
                                    trigger="manual", created_at=at, completed_at=at,
                                    error=error))  # fmt: skip
    db.commit()


def test_a_separate_boot_is_measured(db_session):
    host = _host(db_session)
    # t14 on production, 2026-12-01: 989 MB, 243 MB used.
    _disk(db_session, host, "/boot", 989052928, 242831360, 678223872)
    _disk(db_session, host, "/", 100 * 1024 * MIB, 99 * 1024 * MIB, 1024 * MIB)
    boot = khh.host_facts(db_session, host)["boot"]
    assert boot["mount"] == "/boot" and boot["percent"] == 24.6
    assert boot["free"] == 678223872 and boot["update_refused"] is False


def test_boot_inside_root_is_left_to_the_disk_alerts(db_session):
    host = _host(db_session)
    _disk(db_session, host, "/", 100 * MIB, 95 * MIB, 5 * MIB)
    assert khh.host_facts(db_session, host)["boot"] is None


def test_below_the_agents_floor_kernel_updates_are_refused(db_session):
    host = _host(db_session)
    _disk(db_session, host, "/boot", 1024 * MIB, 900 * MIB, 124 * MIB)
    boot = khh.boot_space(db_session, host.id)
    assert boot["percent"] == 87.9 and boot["update_refused"] is True


def test_a_broken_boot_path_holds_until_a_later_cleanup_ends_well(db_session):
    host = _host(db_session)
    assert khh.broken_boot_path(db_session, host.id) is None
    _run(db_session, host, "boot_path_broken", T0, error="initrd.img-7.0.0-44-generic")
    broken = khh.broken_boot_path(db_session, host.id)
    assert broken["missing"] == "initrd.img-7.0.0-44-generic"
    # A plan, or a run still queued, settles nothing.
    _run(db_session, host, "planned", T0 + timedelta(hours=1), mode="plan")
    _run(db_session, host, "queued", T0 + timedelta(hours=2))
    assert khh.broken_boot_path(db_session, host.id) is not None
    _run(db_session, host, "done", T0 + timedelta(hours=3))
    assert khh.broken_boot_path(db_session, host.id) is None
