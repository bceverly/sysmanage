# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Child host sizing against a real database (ROADMAP 28.32).

The sizing endpoint reads the parent's CPUs, memory and storage inventory
from the ORM, and the child host list returns what was asked for at creation
from ``host_child``.  Both run here on an in-memory SQLite schema built from
the real models, so a column or query mistake fails here rather than in
production.
"""

from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.api import child_host_crud as crud
from backend.api import child_host_sizing as sizing
from backend.api.child_host_models import CreateWslChildHostRequest
from backend.persistence import models
from backend.persistence.db import Base

GIB = 1024**3


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(name="db")
def _db():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(
        engine,
        tables=[
            models.Host.__table__,
            models.StorageDevice.__table__,
            models.HostChild.__table__,
        ],
    )
    factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    with factory() as session:
        host = models.Host(
            fqdn="parent.example.com",
            active=True,
            cpu_threads=8,
            cpu_cores=4,
            memory_total_mb=16384,
        )
        session.add(host)
        session.flush()
        for mount, free in (("/", 200), ("/var", 40)):
            session.add(
                models.StorageDevice(
                    host_id=host.id,
                    device_name=f"dev{mount}",
                    mount_point=mount,
                    available_size_bytes=free * GIB,
                    last_updated=_now(),
                )
            )
        session.commit()
        yield factory, str(host.id)
    engine.dispose()


def _sizing(factory, host_id, **query):
    with patch.object(
        sizing.module_loader, "get_module", return_value=object()
    ), patch.object(sizing, "authorize_on_main"), patch.object(
        sizing, "request_sessionmaker", return_value=factory
    ), patch.object(
        sizing, "sessionmaker", return_value=factory
    ), patch.object(
        sizing.db, "get_engine"
    ):
        return sizing.get_child_host_sizing(
            host_id, current_user="admin@example.com", **query
        )


def test_the_parent_figures_come_from_the_inventory(db):
    factory, host_id = db
    out = _sizing(factory, host_id, child_type="kvm", distribution="")
    assert out["host"]["cpus"] == 8
    assert out["host"]["memory_mb"] == 16384
    # /var covers /var/lib/libvirt/images more closely than /.
    assert out["host"]["disk_free_gb"] == 40
    assert out["host"]["disk_free_reliable"] is True


def test_lxd_free_space_is_reported_unknown(db):
    factory, host_id = db
    out = _sizing(factory, host_id, child_type="lxd", distribution="")
    assert out["host"]["disk_free_reliable"] is False
    assert out["optional"] is True


def test_a_disk_over_the_real_free_space_is_refused(db):
    factory = db[0]
    request = CreateWslChildHostRequest(
        child_type="kvm",
        distribution="ubuntu-24.04",
        hostname="g",
        username="u",
        password="p",
        vm_name="g",
        disk_size="50G",
    )
    with factory() as session:
        host = session.query(models.Host).first()
        with pytest.raises(HTTPException) as exc:
            sizing.resolve_sizing(request, None, session=session, host=host)
        assert exc.value.status_code == 422
        request.disk_size = "30G"
        assert (
            sizing.resolve_sizing(request, None, session=session, host=host)["disk_gb"]
            == 30
        )


def test_the_child_list_shows_the_configured_sizing(db):
    factory, host_id = db
    with factory() as session:
        session.add(
            models.HostChild(
                parent_host_id=host_id,
                child_name="vm1",
                child_type="kvm",
                status="running",
                configured_cpus=4,
                configured_memory_mb=4096,
                configured_disk_gb=40,
            )
        )
        session.add(
            models.HostChild(
                parent_host_id=host_id,
                child_name="Ubuntu",
                child_type="wsl",
                status="running",
            )
        )
        session.commit()
    with patch.object(crud, "_check_container_module"), patch.object(
        crud, "authorize_on_main"
    ), patch.object(crud, "request_sessionmaker", return_value=factory):
        rows = crud.list_child_hosts(host_id, current_user="admin@example.com")
    by_name = {row.child_name: row for row in rows}
    vm = by_name["vm1"]
    assert (vm.configured_cpus, vm.configured_memory_mb, vm.configured_disk_gb) == (
        4,
        4096,
        40,
    )
    wsl = by_name["Ubuntu"]
    assert wsl.configured_cpus is None and wsl.configured_memory_mb is None
