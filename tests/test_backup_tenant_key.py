# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Operator-blind backup keys for tenants (ROADMAP 28.5, MULTITENANT_SAAS).

A tenant gives SysManage only the PUBLIC half of its own key; each host
moves to a fresh repository encrypted to it before its next capture, so the
operator cannot read them, and the repository before it stays read-only and
restorable the operator's way.  SysManage never restores, browses, verifies or clones
them (the runbook does, offline), never rotates them, and only checks the
outside of the optional escrow copy sealed to the operator's key."""

# pylint: disable=redefined-outer-name,unused-argument,unused-import

import uuid
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from backend.api import backups as api
from backend.api import backups_clone as clone_api
from backend.api import backups_tenant_key as key_api
from backend.persistence import models
from backend.services import backup_breakglass, backup_escrow
from backend.services import backup_jobs as jobs
from backend.services import backup_quota, backup_sealed_copy
from backend.services import backup_tenant_key as tenant_key
from backend.services import backup_tick, backup_verify
from tests.services.test_backup_results import _host, _setup
from tests.test_backups_api import (  # noqa: F401  # pylint: disable=unused-import
    MANAGER,
    NOBODY,
    _status,
    sent,
)

PUBLIC = (
    "-----BEGIN PGP PUBLIC KEY BLOCK-----\ntenant\n-----END PGP PUBLIC KEY BLOCK-----\n"
)
NEWER = (
    "-----BEGIN PGP PUBLIC KEY BLOCK-----\nnewer\n-----END PGP PUBLIC KEY BLOCK-----\n"
)
SEALED = "-----BEGIN PGP MESSAGE-----\nsealed\n-----END PGP MESSAGE-----\n"
FINGERPRINTS = {PUBLIC: "T" * 40, NEWER: "U" * 40}


class _Engine:
    """backup_engine's tenant_key_encryption, as far as the server sees it."""

    class EncryptionRefused(Exception):
        pass

    def __init__(self, refuse=False):
        self.calls = []
        self.refuse = refuse

    def tenant_key_encryption(self, db, policy, host, key, has_snapshots):
        if self.refuse:
            raise self.EncryptionRefused("not_pq_ready")
        self.calls.append((policy.host_id, key["fingerprint"], has_snapshots))
        policy.encrypt_public_key = key["public_key"]
        policy.encrypt_fingerprint = key["fingerprint"]
        policy.encrypt_key_ref = None
        policy.tenant_keyed = True
        return {"encrypted": True, "fingerprint": key["fingerprint"]}


def _inspect(armored):
    return FINGERPRINTS[armored.strip() + "\n"], "Tenant <t@example.lab>", "openpgp"


@pytest.fixture
def saas():
    """A tenant of a multi-tenant server with the engine that can do it."""
    found = _Engine()
    with patch.object(tenant_key, "multitenant", return_value=True), patch.object(
        backup_escrow, "backup_engine", return_value=found
    ), patch.object(tenant_key, "inspect_key", side_effect=_inspect), patch.object(
        tenant_key, "notify", return_value=True
    ):
        yield found


def _save(session, key=PUBLIC, understood=True):
    body = key_api.TenantKeyBody(public_key=key, lost_key_understood=understood)
    return key_api.save_tenant_key(body, session, MANAGER)


def test_a_single_tenant_server_shows_nothing_and_refuses(session):
    assert tenant_key.status(session) == {"applies": False}
    with pytest.raises(tenant_key.TenantKeyRefused) as refused:
        tenant_key.save_key(session, PUBLIC, "ops", True)
    assert refused.value.status == 404


def test_a_tenant_without_the_engine_is_told_it_needs_it(session):
    with patch.object(tenant_key, "multitenant", return_value=True):
        assert tenant_key.status(session) == {"applies": False, "multitenant": True}
        with pytest.raises(tenant_key.TenantKeyRefused) as refused:
            tenant_key.save_key(session, PUBLIC, "ops", True)
    assert refused.value.status == 402


@pytest.mark.asyncio
async def test_saving_needs_manage_backups_and_the_lost_key_warning(session, saas):
    body = key_api.TenantKeyBody(public_key=PUBLIC, lost_key_understood=True)
    assert await _status(lambda: key_api.save_tenant_key(body, session, NOBODY)) == 403
    assert await _status(lambda: _save(session, understood=False)) == 422
    assert tenant_key.current(session) is None


def test_a_secret_key_is_refused_before_anything_reads_it():
    for secret in (
        # nosemgrep: generic.secrets.security.detected-pgp-private-key-block.detected-pgp-private-key-block -- a fake armor header with no key in it, to prove secret keys are refused
        "-----BEGIN PGP PRIVATE KEY BLOCK-----\nx\n",
        "restate-secret-key 1\nkem ML-KEM-1024+X448\nid 0123456789ABCDEF\nseed x\n",
    ):
        with pytest.raises(tenant_key.TenantKeyRefused) as refused:
            tenant_key.inspect_key(secret)
        assert refused.value.status == 422 and "SECRET" in str(refused.value)


def test_a_post_quantum_public_key_is_named_by_its_id():
    pq = "restate-public-key 1\nkem ML-KEM-1024+X448\nid 0123456789ABCDEF\nkey AAAA\n"
    assert tenant_key.inspect_key(pq) == ("0123456789ABCDEF", None, "post-quantum")


def test_saving_keeps_the_key_audits_it_and_says_the_lost_key_risk(session, saas):
    found = _save(session)
    row = tenant_key.current(session)
    assert row.fingerprint == "T" * 40 and row.lost_key_ack_by == "ops@example.com"
    assert found["key"]["fingerprint"] == "T" * 40
    assert found["lost_key_risk"] is True and found["hosts"] == 0
    audit = session.query(models.AuditLog).all()
    assert any(a.description == "Backup tenant key saved" for a in audit)
    tenant_key.notify.assert_called_once()


def test_a_new_repository_is_encrypted_to_the_tenant_key_before_its_first_capture(
    session, saas
):
    s = _setup(session)
    _save(session)
    assert backup_quota.encrypt_first(session, s.policy, s.host) is True
    assert saas.calls == [(s.host.id, "T" * 40, False)]
    assert s.policy.tenant_keyed and jobs.escrow_keyed(s.policy)
    # Keyed now: the next pass goes ahead.
    assert backup_quota.encrypt_first(session, s.policy, s.host) is False


def _snapshot(session, s):
    session.add(models.BackupSnapshot(id=uuid.uuid4(), policy_id=s.policy.id,
                                      host_id=s.host.id, name="20261201T000000Z",
                                      created_at=jobs.now(), seen_at=jobs.now()))  # fmt: skip
    session.flush()


def test_a_repository_with_snapshots_switches_to_a_fresh_tenant_keyed_one(
    session, saas
):
    # Bryan, 2026-12-24: a fresh repository; the engine keeps the old one
    # read-only as the previous one (never re-encrypted in place).
    s = _setup(session)
    _snapshot(session, s)
    _save(session)
    assert tenant_key.encrypt_first(session, s.policy, s.host) is True
    assert saas.calls == [(s.host.id, "T" * 40, True)]
    assert s.policy.tenant_keyed


def test_a_host_that_cannot_switch_yet_keeps_backing_up_where_it_is(session, saas):
    s = _setup(session)
    _snapshot(session, s)
    _save(session)
    saas.refuse = True  # e.g. it still keeps an earlier repository
    assert tenant_key.encrypt_first(session, s.policy, s.host) is None
    assert backup_quota.encrypt_first(session, s.policy, s.host) is False
    assert not s.policy.tenant_keyed
    assert tenant_key.status(session)["waiting"] == 1


def test_the_server_policy_is_never_tenant_keyed(session, saas):
    s = _setup(session)
    s.policy.server_preset = True
    _save(session)
    assert tenant_key.encrypt_first(session, s.policy, s.host) is None


def test_an_engine_refusal_makes_the_first_capture_wait(session, saas):
    s = _setup(session)
    _save(session)
    saas.refuse = True
    assert tenant_key.encrypt_first(session, s.policy, s.host) is True
    assert not jobs.encrypted(s.policy)  # never written in the clear


def test_no_tenant_key_leaves_the_pool_rule_alone(session, saas):
    s = _setup(session)
    assert tenant_key.encrypt_first(session, s.policy, s.host) is None


def test_a_new_key_moves_the_tenant_keyed_repositories_to_it(session, saas):
    s = _setup(session)
    _save(session)
    tenant_key.encrypt_first(session, s.policy, s.host)
    found = _save(session, key=NEWER)
    assert saas.calls[-1] == (s.host.id, "U" * 40, True)
    assert s.policy.encrypt_fingerprint == "U" * 40
    assert [k["fingerprint"] for k in found["earlier_keys"]] == ["T" * 40]
    assert found["hosts"] == 1


def test_saving_the_same_key_again_changes_nothing(session, saas):
    _save(session)
    _save(session)
    assert session.query(models.BackupTenantKey).count() == 1


def test_retiring_stops_new_repositories_using_it(session, saas):
    _save(session)
    found = key_api.retire_tenant_key(session, MANAGER)
    assert (
        found["key"] is None
        and found["earlier_keys"][0]["retired_by"] == "ops@example.com"
    )
    s = _setup(session)
    assert tenant_key.encrypt_first(session, s.policy, s.host) is None
    tenant_key.notify.assert_called_with(
        session, "ops@example.com", "T" * 40, removed=True
    )


def _tenant_keyed(session):
    s = _setup(session)
    s.policy.encrypt_public_key = PUBLIC
    s.policy.encrypt_fingerprint = "T" * 40
    s.policy.tenant_keyed = True
    session.flush()
    return s


def test_sysmanage_never_restores_browses_or_verifies_a_tenant_keyed_backup(session):
    s = _tenant_keyed(session)
    with pytest.raises(HTTPException) as refused:
        api.key_needed(jobs.CURRENT, s.policy)
    assert refused.value.status_code == 409
    assert refused.value.detail == tenant_key.TENANT_KEY_ONLY
    s.policy.verify_interval_days = 30
    s.policy.host_abilities = '["verify", "decrypt"]'
    with patch.object(backup_verify, "due", return_value=True), \
            patch.object(jobs, "queue_verify") as queued:  # fmt: skip
        assert (
            backup_verify.maybe_verify(session, s.policy, s.host, jobs.now()) is False
        )
    queued.assert_not_called()


def test_the_server_backup_keeps_its_own_refusal(session):
    s = _tenant_keyed(session)
    s.policy.tenant_keyed, s.policy.server_preset = False, True
    assert tenant_key.refusal_text(s.policy) == api.ESCROW_ONLY


def test_clone_and_rebuild_refusals_name_the_tenant_key(session):
    s = _tenant_keyed(session)
    assert tenant_key.refusal_code("escrow_keyed", s.policy) == "tenant_keyed"
    assert tenant_key.refusal_code("no_proxy", s.policy) == "no_proxy"
    assert (
        "organization" in clone_api._messages()["tenant_keyed"]
    )  # pylint: disable=protected-access


def test_the_break_glass_export_has_nothing_of_it(session):
    _tenant_keyed(session)
    assert backup_breakglass.encrypted_pairs(session) == []


def test_the_scheduler_never_rotates_a_key_sysmanage_does_not_hold(session):
    s = _tenant_keyed(session)

    class _Rotator:
        policies = None

        def rotate_due(self, db, target, policies, now=None, logger=None):
            _Rotator.policies = list(policies)
            return 0

    with patch.object(backup_tick, "_encryption_engine", return_value=_Rotator()):
        backup_tick.rotate_keys(session, s.target, jobs.now())
    assert _Rotator.policies is None  # nothing left to offer it


# --- the escrow copy -------------------------------------------------------

OPERATOR = {"fingerprint": "O" * 40, "uid": "Operator", "public_key": "pub",
            "key_ids": ["1111222233334444"]}  # fmt: skip


def _escrow(session, recipients):
    body = key_api.SealedCopyBody(sealed_key=SEALED)
    with patch.object(tenant_key, "operator_escrow", return_value=OPERATOR), \
            patch.object(backup_sealed_copy, "recipients", return_value=recipients):  # fmt: skip
        return key_api.save_sealed_copy(body, session, MANAGER)


@pytest.mark.asyncio
async def test_the_escrow_copy_must_be_sealed_to_the_operator_key(session, saas):
    _save(session)
    assert await _status(lambda: _escrow(session, {"AAAABBBBCCCCDDDD"})) == 422
    found = _escrow(session, {"1111222233334444"})
    assert found["key"]["escrow"]["recipient"] == "O" * 40
    assert found["lost_key_risk"] is False
    assert found["operator_escrow"]["fingerprint"] == "O" * 40
    assert "key_ids" not in found["operator_escrow"]
    removed = key_api.remove_sealed_copy(session, MANAGER)
    assert removed["key"]["escrow"] is None and removed["lost_key_risk"] is True


@pytest.mark.asyncio
async def test_no_escrow_copy_without_a_key_or_an_operator_key(session, saas):
    assert await _status(lambda: _escrow(session, {"1111222233334444"})) == 409
    _save(session)
    body = key_api.SealedCopyBody(sealed_key=SEALED)
    with patch.object(tenant_key, "operator_escrow", return_value=None):
        assert (
            await _status(lambda: key_api.save_sealed_copy(body, session, MANAGER))
            == 409
        )


def test_the_operator_key_comes_from_the_operator_config_file(tmp_path):
    path = tmp_path / "operator-escrow.asc"
    path.write_text(PUBLIC, encoding="utf-8")
    tenant_key._OPERATOR_CACHE.clear()  # pylint: disable=protected-access
    with patch.object(tenant_key.config, "get_multitenancy_config",
                      return_value={"operator_escrow_key": str(path)}), \
            patch.object(tenant_key, "inspect_key", side_effect=_inspect), \
            patch.object(backup_sealed_copy, "encryption_key_ids",
                         return_value={"1111222233334444"}):  # fmt: skip
        found = tenant_key.operator_escrow()
    assert found["fingerprint"] == "T" * 40 and found["key_ids"] == ["1111222233334444"]
    with patch.object(tenant_key.config, "get_multitenancy_config",
                      return_value={"operator_escrow_key": str(tmp_path / "gone")}):  # fmt: skip
        assert tenant_key.operator_escrow() is None
    with patch.object(tenant_key.config, "get_multitenancy_config", return_value={}):
        assert tenant_key.operator_escrow() is None


# --- the notice and the key check ------------------------------------------


def test_the_backup_managers_are_told_when_the_key_changes(session):
    from backend.services.email_service import (  # pylint: disable=import-outside-toplevel
        email_service,
    )

    sent_mail = []
    with patch.object(email_service, "is_enabled", return_value=True), patch.object(
        email_service, "send_email",
        side_effect=lambda to, subject, body, tenant_id=None: sent_mail.append(
            (to, subject, body)) or True,
    ), patch.object(backup_escrow, "backup_managers", return_value=["a@example.com"]):  # fmt: skip
        assert tenant_key.notify(session, "ops@example.com", "T" * 40) is True
        assert tenant_key.notify(session, "ops@example.com", "T" * 40, removed=True)
    assert "changed" in sent_mail[0][1] and "T" * 40 in sent_mail[0][2]
    assert "removed" in sent_mail[1][1]
    with patch.object(email_service, "is_enabled", return_value=False):
        assert tenant_key.notify(session, "ops@example.com", "T" * 40) is False


def test_an_openpgp_key_is_read_by_the_break_glass_reader():
    with patch.object(backup_breakglass, "inspect_recipient",
                      return_value=("F" * 40, "Tenant")):  # fmt: skip
        assert tenant_key.inspect_key(PUBLIC) == ("F" * 40, "Tenant", "openpgp")
    with patch.object(backup_breakglass, "inspect_recipient",
                      side_effect=backup_breakglass.BreakGlassRefused("no")):  # fmt: skip
        with pytest.raises(tenant_key.TenantKeyRefused) as refused:
            tenant_key.inspect_key(PUBLIC)
    assert refused.value.status == 422


# --- the repository kept before a tenant-keyed one (Bryan, 2026-12-24) -----


def _kept_previous(session, key_ref):
    s = _tenant_keyed(session)
    s.policy.repository_dir = jobs.repo_dir(s.host) + "-tenant"
    s.policy.previous_repository_dir = jobs.repo_dir(s.host) + "-enc"
    s.policy.host_abilities = '["decrypt"]'
    session.add(models.BackupPolicyKey(id=uuid.uuid4(), policy_id=s.policy.id,
                                       fingerprint="A" * 40, key_ref=key_ref,
                                       created_at=jobs.now()))  # fmt: skip
    session.flush()
    return s


def test_the_previous_repository_restores_with_the_operator_key(session):
    s = _kept_previous(session, "sysmanage/tenant/t/backup-keys/p/AAAA")
    assert tenant_key.previous_sealed(s.policy) is True
    assert api.key_needed(jobs.PREVIOUS, s.policy) is True  # released as before
    with pytest.raises(HTTPException) as refused:
        api.key_needed(jobs.CURRENT, s.policy)  # the tenant's: never
    assert refused.value.detail == tenant_key.TENANT_KEY_ONLY


def test_a_plain_previous_repository_needs_no_key(session):
    s = _kept_previous(session, None)  # the tenant key's own row has no ref
    assert tenant_key.previous_sealed(s.policy) is False
    assert api.key_needed(jobs.PREVIOUS, s.policy) is False
    s.policy.tenant_keyed = False  # an ordinary encrypted policy: plain before
    assert jobs.needs_secret_key(jobs.PREVIOUS, s.policy) is False
