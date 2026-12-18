# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Four-eyes for fleet-wide power (ROADMAP 28.5, Bryan 2026-12-18): an Ubuntu
Pro enrollment aimed at more hosts than the tenant's threshold waits for a
second person holding Attach Ubuntu Pro.  A custom key waits in OpenBAO -- the
stored request has only its path -- and is deleted when the request is carried
out, rejected, withdrawn or expires."""

# pylint: disable=redefined-outer-name,unused-argument

from datetime import timedelta
from unittest.mock import patch

import pytest

from backend.api import backups_four_eyes as eyes_api
from backend.api import ubuntu_pro_settings as pro
from backend.persistence import models
from backend.security.roles import SecurityRoles
from backend.services import backup_four_eyes as four_eyes
from backend.services import backup_jobs as jobs
from backend.services import fleet_four_eyes, ubuntu_pro_key_hold
from tests.services.test_fleet_four_eyes import (  # noqa: F401  pylint: disable=unused-import
    _hosts,
    _person,
    _request,
    ops_engine,
    setting,
)

KEY = "C1234567890abcdef"
ALICE = _person("alice@example.com", SecurityRoles.ATTACH_UBUNTU_PRO)
BOB = _person("bob@example.com", SecurityRoles.ATTACH_UBUNTU_PRO)


class FakeVault:
    def __init__(self):
        self.secrets = {}

    def store_secret(self, secret_name, secret_data, secret_type, secret_subtype):
        path = f"secret/data/{secret_type}/{secret_subtype}/{secret_name}"
        self.secrets[path] = secret_data
        return {"vault_path": path}

    def retrieve_secret(self, path):
        return {"content": self.secrets[path]} if path in self.secrets else {}

    def delete_secret(self, path):
        self.secrets.pop(path, None)
        return True


@pytest.fixture
def vault():
    fake = FakeVault()
    with patch.object(
        ubuntu_pro_key_hold.tenant_key_vault, "vault_for_writes", return_value=fake
    ), patch.object(
        ubuntu_pro_key_hold.tenant_key_vault, "vault_for_reference", return_value=fake
    ):
        yield fake


@pytest.fixture
def attached():
    sent = []

    def fake(**kwargs):
        data = kwargs["message_data"]["data"]
        sent.append((str(kwargs["host_id"]), data["parameters"]["token"]))

    with patch.object(pro.queue_ops, "enqueue_message", side_effect=fake), patch.object(
        pro, "audit_sent"
    ):
        yield sent


def _custom(ids):
    return pro.UbuntuProEnrollmentRequest(
        host_ids=ids, use_master_key=False, custom_key=KEY
    )


def test_a_custom_key_waits_in_openbao_never_in_the_database(
    session, ops_engine, setting, vault, attached
):
    ids = [str(h.id) for h in _hosts(session, 4)]
    held = pro.enroll_hosts_in_ubuntu_pro(_custom(ids), session, None, ALICE)
    assert (
        held["status"] == four_eyes.AWAITING and held["kind"] == pro.UBUNTU_PRO_ENROLL
    )
    assert attached == []
    row = _request(session, held)
    assert KEY not in row.body and list(vault.secrets.values()) == [KEY]
    out = eyes_api.approve_restore(held["request_id"], session, BOB)
    assert sorted(attached) == sorted((i, KEY) for i in ids)
    assert all(r["success"] for r in out["result"]["results"])
    assert vault.secrets == {}  # carried out: the key is gone


@pytest.mark.parametrize("decide", ["reject", "withdraw"])
def test_a_rejected_or_withdrawn_request_deletes_the_key(
    session, ops_engine, setting, vault, attached, decide
):
    ids = [str(h.id) for h in _hosts(session, 4)]
    held = pro.enroll_hosts_in_ubuntu_pro(_custom(ids), session, None, ALICE)
    assert len(vault.secrets) == 1
    if decide == "reject":
        eyes_api.reject_restore(
            held["request_id"], eyes_api.RejectBody(reason="no"), session, BOB
        )
    else:
        eyes_api.withdraw_restore(held["request_id"], session, ALICE)
    assert vault.secrets == {} and attached == []


def test_an_expired_request_deletes_the_key_without_anyone_looking(
    session, ops_engine, setting, vault, attached
):
    ids = [str(h.id) for h in _hosts(session, 4)]
    held = pro.enroll_hosts_in_ubuntu_pro(_custom(ids), session, None, ALICE)
    later = jobs.now() + timedelta(hours=ops_engine.REQUEST_TTL_HOURS + 1)
    assert four_eyes.expire_due(session, later) == 1
    assert _request(session, held).status == "expired" and vault.secrets == {}


def test_the_master_key_request_stores_no_key(
    session, ops_engine, setting, vault, attached
):
    session.add(
        models.UbuntuProSettings(
            master_key="Cmaster",
            organization_name="org",
            created_at=jobs.now(),
            updated_at=jobs.now(),
        )
    )
    session.commit()
    ids = [str(h.id) for h in _hosts(session, 4)]
    body = pro.UbuntuProEnrollmentRequest(host_ids=ids)
    held = pro.enroll_hosts_in_ubuntu_pro(body, session, None, ALICE)
    assert vault.secrets == {} and "Cmaster" not in _request(session, held).body
    eyes_api.approve_restore(held["request_id"], session, BOB)
    assert {token for _h, token in attached} == {"Cmaster"}


def test_a_few_hosts_enroll_at_once(session, ops_engine, setting, vault, attached):
    ids = [str(h.id) for h in _hosts(session, 3)]
    out = pro.enroll_hosts_in_ubuntu_pro(_custom(ids), session, None, ALICE)
    assert len(out["results"]) == 3 and len(attached) == 3 and vault.secrets == {}


def test_openbao_unavailable_holds_nothing_and_sends_nothing(
    session, ops_engine, setting, attached
):
    class Broken(FakeVault):
        def store_secret(self, *args, **kwargs):
            raise ConnectionError("down")

    ids = [str(h.id) for h in _hosts(session, 4)]
    with patch.object(
        ubuntu_pro_key_hold.tenant_key_vault, "vault_for_writes", return_value=Broken()
    ), pytest.raises(pro.HTTPException) as refused:
        pro.enroll_hosts_in_ubuntu_pro(_custom(ids), session, None, ALICE)
    assert refused.value.status_code == 503 and attached == []
    assert session.query(models.BackupRestoreRequest).count() == 0


def test_the_kind_is_registered():
    assert pro.UBUNTU_PRO_ENROLL in fleet_four_eyes.FLEET_KINDS
    assert (
        four_eyes.KINDS[pro.UBUNTU_PRO_ENROLL].role == SecurityRoles.ATTACH_UBUNTU_PRO
    )
