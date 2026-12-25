# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A deleted Mac's volume owner password never stays behind (28.17): a host
deleted by any path but remove_host has its row removed and its OpenBAO
entry deleted by the secret-delete tick, and a delete OpenBAO refused at
remove_host is retried there."""

# pylint: disable=redefined-outer-name,protected-access

import uuid
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.persistence import models
from backend.persistence.db import Base
from backend.persistence.models import AutomationSecretDelete
from backend.services import automation_secret_deletes as deletes
from backend.services import volume_owner_credentials as credentials


@pytest.fixture
def engine():
    eng = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


def _host(session):
    host = models.Host(id=uuid.uuid4(), fqdn=f"{uuid.uuid4().hex[:8]}.example",
                       active=True, platform="macOS")  # fmt: skip
    session.add(host)
    session.flush()
    return host


def _row(session, host_id, path):
    session.add(models.HostVolumeOwner(host_id=host_id, username="admin",
                                       vault_path=path, set_at=deletes._now()))  # fmt: skip
    session.flush()


def test_sweep_removes_only_the_rows_of_deleted_hosts(engine):
    session = sessionmaker(bind=engine)()
    kept = _host(session)
    _row(session, kept.id, "secret/data/secrets/volume_owner/server/kept")
    _row(session, uuid.uuid4(), "secret/data/secrets/volume_owner/server/gone")
    session.commit()
    paths = credentials.sweep_orphans(session)
    session.commit()
    assert paths == ["secret/data/secrets/volume_owner/server/gone"]
    assert [r.host_id for r in session.query(models.HostVolumeOwner)] == [kept.id]
    assert credentials.sweep_orphans(session) == []
    session.close()


def test_the_tick_keeps_the_orphans_path_due_now_and_deletes_it(engine):
    session = sessionmaker(bind=engine)()
    _row(session, uuid.uuid4(), "secret/data/secrets/volume_owner/server/gone")
    session.commit()
    session.close()
    assert deletes.sweep_volume_owner_orphans(engine) == 1
    check = sessionmaker(bind=engine)()
    pending = check.query(AutomationSecretDelete).all()
    assert [p.secret_ref for p in pending] == [
        "secret/data/secrets/volume_owner/server/gone"
    ]
    assert pending[0].next_attempt_at <= deletes._now()
    assert check.query(models.HostVolumeOwner).count() == 0
    check.close()
    # A second sweep finds nothing and records nothing twice.
    assert deletes.sweep_volume_owner_orphans(engine) == 0

    class Vault:
        deleted = []

        def delete_secret(self, path):
            self.deleted.append(path)

    vault = Vault()
    summary = deletes.retry_due(engine, vault=vault)
    assert summary == {"done": 1, "failed": 0}
    assert vault.deleted == ["secret/data/secrets/volume_owner/server/gone"]


def test_a_failing_sweep_does_not_stop_the_retries(engine):
    with patch.object(
        deletes, "sweep_volume_owner_orphans", side_effect=RuntimeError("db")
    ):
        deletes._sweep(engine, "tenant-x")  # logged, not raised


def test_remove_host_keeps_a_refused_delete_to_retry():
    from backend.services import host_removal  # noqa: PLC0415

    host = models.Host(id=uuid.uuid4(), fqdn="mac.example")
    session = sessionmaker()()
    with patch.object(host_removal._backup_gone, "retain_host"), patch.object(
        host_removal._volume_owner, "clear", return_value="secret/data/x"
    ), patch.object(
        host_removal._volume_owner, "delete_entry", return_value=False
    ), patch.object(
        session, "query"
    ), patch.object(
        session, "commit"
    ), patch.object(
        host_removal, "sessionmaker"
    ), patch(
        "backend.services.host_tenant_index.unbind_host"
    ), patch.object(
        deletes, "record"
    ) as record:
        host_removal.remove_host(session, host, "op", None)
    record.assert_called_once_with("secret/data/x")


def test_remove_host_records_nothing_when_openbao_deleted_it():
    from backend.services import host_removal  # noqa: PLC0415

    host = models.Host(id=uuid.uuid4(), fqdn="mac.example")
    session = sessionmaker()()
    with patch.object(host_removal._backup_gone, "retain_host"), patch.object(
        host_removal._volume_owner, "clear", return_value=None
    ), patch.object(
        host_removal._volume_owner, "delete_entry", return_value=True
    ), patch.object(
        session, "query"
    ), patch.object(
        session, "commit"
    ), patch.object(
        host_removal, "sessionmaker"
    ), patch(
        "backend.services.host_tenant_index.unbind_host"
    ), patch.object(
        deletes, "record"
    ) as record:
        host_removal.remove_host(session, host, "op", None)
    record.assert_not_called()
