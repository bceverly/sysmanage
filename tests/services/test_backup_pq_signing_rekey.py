# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""ROADMAP 28.18: snapshots dual-signed (OpenPGP + ML-DSA-87/Ed448, restate
5.4) once the storage host and its proxy can, and an existing repository
moved onto its post-quantum key (restate 5.5 rekey): preview, start, the
grant, the host's run, the read-back with the post-quantum key alone, and
the undo journal's removal."""

import json
from datetime import datetime

import pytest

from backend.persistence import models
from backend.services import backup_host_reply as reply
from backend.services import backup_jobs as jobs
from backend.services import backup_key_release as release
from backend.services import backup_proxy as proxy
from backend.services import backup_rekey as rekey
from backend.services import backup_results as results
from backend.services import backup_signing as signing
from tests.services.test_backup_results import (  # noqa: F401  # pylint: disable=unused-import
    _result,
    _setup,
    sent,
)

PUBLIC = "-----BEGIN PGP PUBLIC KEY BLOCK-----\nsigner\n"
PQ_PUBLIC = (
    "restate-signing-public-key 1\nalg ML-DSA-87+Ed448\nid 00AA\nname s\nkey x\n"
)
# nosemgrep: detected-pgp-private-key-block -- a truncated armor header as test input, no key material
SECRET = "-----BEGIN PGP PRIVATE KEY BLOCK-----\nsigner\n"
PQ_SIGN_SECRET = "restate-signing-secret-key 1\nalg ML-DSA-87+Ed448\nid 00AA\n"
OLD_SECRET = "-----BEGIN PGP PRIVATE KEY BLOCK-----\nold\n"  # nosemgrep: detected-pgp-private-key-block
PQ_SECRET = "restate-secret-key 1\nkem ML-KEM-1024+X448\nid 0011223344556677\nseed x\n"
KEM_PUBLIC = "restate-public-key 1\nkem ML-KEM-1024+X448\nid 0011223344556677\nkey y\n"


class _Engine:
    def __init__(self):
        self.made = []

    def signing_secret_key(self, _target):
        return SECRET

    def signing_secret_keys(self, target):
        keys = [SECRET]
        if target.sign_pq_key_ref:
            keys.append(PQ_SIGN_SECRET)
        return keys

    def enable_pq_signing(self, _db, target, policies):
        self.made.append(target.id)
        target.sign_pq_public_key = PQ_PUBLIC
        target.sign_pq_fingerprint = "00AA"
        target.sign_pq_key_ref = "secret/data/pq"
        for policy in policies:
            policy.config_version += 1


@pytest.fixture
def loaded(monkeypatch):
    found = {"backup_engine": _Engine()}
    for module in (release, signing, rekey):
        monkeypatch.setattr(module.module_loader, "get_module", found.get)
    monkeypatch.setattr(
        release.backup_keys_read, "secret_keys",
        lambda policy, db=None: [OLD_SECRET, PQ_SECRET],
    )  # fmt: skip
    return found["backup_engine"]


def _signing(session, s, storage=("sign", "signatures"), host=()):
    s.target.sign_public_key = PUBLIC
    s.target.sign_fingerprint = "B" * 40
    s.target.sign_key_ref = "secret/data/signer"
    s.target.signing_enabled_at = datetime(2026, 11, 2)
    s.policy.storage_abilities = json.dumps(list(storage))
    s.policy.host_abilities = json.dumps(list(host))
    session.commit()


def _pq(session, s):
    s.target.sign_pq_public_key = PQ_PUBLIC
    s.target.sign_pq_fingerprint = "00AA"
    s.target.sign_pq_key_ref = "secret/data/pq"
    session.commit()


# --- dual signatures --------------------------------------------------------


def test_the_pq_signer_is_made_only_once_the_storage_host_dual_signs(session, loaded):
    s = _setup(session)
    _signing(session, s)
    assert signing.add_pq_signer(session, s.target) is False  # storage too old
    s.policy.storage_abilities = json.dumps(["sign", signing.DUAL])
    before = s.policy.config_version
    assert signing.add_pq_signer(session, s.target) is True
    assert loaded.made == [s.target.id] and s.policy.config_version == before + 1
    assert signing.add_pq_signer(session, s.target) is False  # once


def test_no_pq_signer_without_signing_or_engine(session, monkeypatch):
    s = _setup(session)
    s.policy.storage_abilities = json.dumps([signing.DUAL])
    assert signing.add_pq_signer(session, s.target) is False  # signing is off
    _signing(session, s, storage=(signing.DUAL,))
    monkeypatch.setattr(signing.module_loader, "get_module", lambda _name: None)
    assert signing.add_pq_signer(session, s.target) is False


def test_a_failed_pq_keygen_is_logged_not_raised(session, loaded, monkeypatch):
    s = _setup(session)
    _signing(session, s, storage=(signing.DUAL,))

    def boom(*_args):
        raise RuntimeError("no ML-DSA")

    monkeypatch.setattr(loaded, "enable_pq_signing", boom)
    assert signing.add_pq_signer(session, s.target) is False


def test_hosts_get_the_pq_public_key_only_when_their_restate_checks_both(session):
    s = _setup(session)
    _signing(session, s)
    _pq(session, s)
    host = jobs.host_configuration(s.policy, s.target, s.host)
    assert host["trusted_key"] == PUBLIC and "trusted_pq_key" not in host
    # A dual-checking restate under an agent whose helper refuses the key
    # file (before 3.16.1.52): no key, so its configure is not refused.
    s.policy.host_abilities = json.dumps([signing.DUAL])
    host = jobs.host_configuration(s.policy, s.target, s.host)
    assert "trusted_pq_key" not in host
    s.policy.host_abilities = json.dumps([signing.DUAL, signing.PQ_FILE])
    host = jobs.host_configuration(s.policy, s.target, s.host)
    assert host["trusted_pq_key"] == PQ_PUBLIC
    assert "secret" not in json.dumps(host)


def test_the_storage_listing_gets_the_pq_key_with_dual_storage(session):
    s = _setup(session)
    _signing(session, s)
    _pq(session, s)
    storage = jobs.storage_configuration(s.policy, s.target, s.host)
    assert storage["trusted_key"] == PUBLIC and "trusted_pq_key" not in storage
    s.policy.storage_abilities = json.dumps(["sign", "signatures", signing.DUAL])
    storage = jobs.storage_configuration(s.policy, s.target, s.host)
    assert "trusted_pq_key" not in storage  # its agent cannot store the key
    s.policy.storage_abilities = json.dumps(
        ["sign", "signatures", signing.DUAL, signing.PQ_FILE]
    )
    storage = jobs.storage_configuration(s.policy, s.target, s.host)
    assert storage["trusted_pq_key"] == PQ_PUBLIC


def test_a_sign_run_gets_both_keys_only_when_dual(session, sent, loaded):
    s = _setup(session)
    _signing(session, s)
    _pq(session, s)
    run = signing.queue_sign(session, s.policy, s.nas.id, "20261222T120000Z")
    session.commit()
    assert release.release(session, str(s.nas.id), run.id) == [SECRET]
    s.policy.storage_abilities = json.dumps(["sign", signing.DUAL])
    run = signing.queue_sign(session, s.policy, s.nas.id, "20261222T130000Z")
    session.commit()
    assert release.release(session, str(s.nas.id), run.id) == [SECRET, PQ_SIGN_SECRET]


def test_new_host_and_storage_abilities_are_kept(session):
    from backend.services import backup_host_reply  # noqa: PLC0415

    s = _setup(session)
    before = s.policy.config_version
    backup_host_reply.store_abilities(s.policy, [signing.DUAL, "rekey", "bogus"])
    assert set(jobs.abilities(s.policy)) == {signing.DUAL, "rekey"}
    assert s.policy.config_version == before + 1  # trusted_pq_key goes out
    jobs.store_storage_abilities(s.policy, [signing.DUAL, "rekey_undo", "x"])
    assert set(jobs.storage_abilities(s.policy)) == {signing.DUAL, "rekey_undo"}


# --- rekey ------------------------------------------------------------------


def _ready(session, s, signed=True):
    s.policy.encrypt_public_key = KEM_PUBLIC
    s.policy.encrypt_fingerprint = "0011223344556677"
    s.policy.encrypt_key_ref = "secret/data/kem"
    s.policy.host_abilities = json.dumps(["decrypt", "verify", rekey.HOST_ABILITY])
    s.policy.storage_abilities = json.dumps(
        ["sign", "post_quantum_keys", rekey.STORAGE_ABILITY]
    )
    s.policy.proxy_token_sha256 = "c" * 64  # the host has made its token
    if signed:
        s.target.sign_public_key = PUBLIC
        s.target.sign_fingerprint = "B" * 40
        s.target.sign_key_ref = "secret/data/signer"
    session.commit()


def _run(session, action):
    return (
        session.query(models.BackupRun)
        .filter_by(action=action)
        .order_by(models.BackupRun.queued_at.desc())
        .first()
    )


def test_rekey_is_unavailable_until_every_gate_passes(session, loaded, monkeypatch):
    s = _setup(session)
    assert rekey.unavailable(session, s.policy) == "not_encrypted"
    s.policy.encrypt_public_key = PUBLIC
    assert rekey.unavailable(session, s.policy) == "not_post_quantum"
    s.policy.encrypt_public_key = KEM_PUBLIC
    assert rekey.unavailable(session, s.policy) == "host_restate"
    s.policy.host_abilities = json.dumps([rekey.HOST_ABILITY])
    assert rekey.unavailable(session, s.policy) == "storage_restate"
    s.policy.storage_abilities = json.dumps([rekey.STORAGE_ABILITY])
    assert rekey.unavailable(session, s.policy) is None
    monkeypatch.setattr(rekey.module_loader, "get_module", lambda _name: None)
    assert rekey.unavailable(session, s.policy) == "no_engine"
    assert rekey.state(session, s.policy) == {
        "state": "unavailable",
        "reason": "no_engine",
    }


def test_preview_is_a_keyless_dry_run_on_the_host(session, sent, loaded):
    s = _setup(session)
    _ready(session, s)
    run = rekey.preview(session, s.policy, "admin")
    params = json.loads(run.parameters)
    assert str(run.host_id) == str(s.host.id) and run.action == rekey.PREVIEW
    assert params["action"] == "rekey" and params["dry_run"] is True
    assert "needs_key" not in params
    assert rekey.state(session, s.policy)["state"] == rekey.PREVIEWING
    with pytest.raises(rekey.RekeyRefused):
        rekey.preview(session, s.policy, "admin")  # one at a time
    results.record_result(session, s.host.id, _result(
        run, files=11, bytes=4096, already_post_quantum=0,
        ages=[{"min_days": 0, "max_days": 30, "files": 11, "bytes": 4096}]))  # fmt: skip
    view = rekey.state(session, s.policy)
    assert view["state"] == rekey.IDLE and view["preview"]["result"]["files"] == 11


def test_the_whole_flow(session, sent, loaded):
    s = _setup(session)
    _ready(session, s)
    host = session.get(models.Host, s.host.id)
    assert proxy._grants(s.policy, host)[0]["operations"] == ["append", "read"]
    rekey.start(session, s.policy, jobs.now())
    session.commit()
    grant = proxy._grants(s.policy, host)[0]
    assert grant["operations"] == ["append", "read", "rekey"]
    assert grant["rekey_to"] == ["0011223344556677"]
    # Not before the storage host has acknowledged that grant.
    assert rekey.tick(session, s.policy) is False
    assert rekey.state(session, s.policy)["state"] == rekey.WAITING
    s.policy.storage_acked_version = s.policy.config_version
    assert rekey.tick(session, s.policy) is True
    run = _run(session, rekey.REKEY)
    assert json.loads(run.parameters)["needs_key"] is True
    assert str(run.host_id) == str(s.host.id)
    assert rekey.tick(session, s.policy) is False  # one run
    answer = release.release_answer(session, str(s.host.id), str(run.id))
    assert answer == {"keys": [OLD_SECRET, PQ_SECRET], "sign_keys": [SECRET]}
    results.record_result(session, s.host.id, _result(run, files=11, resigned=2))
    check = _run(session, rekey.CHECK)
    assert json.loads(check.parameters)["action"] == "verify"
    # The read-back gets the post-quantum key ALONE.
    assert release.release(session, str(s.host.id), str(check.id)) == [PQ_SECRET]
    assert rekey.state(session, s.policy)["state"] == rekey.CHECKING
    results.record_result(session, s.host.id, _result(check))
    assert s.policy.rekey_checked_at is not None
    assert proxy._grants(s.policy, host)[0]["operations"] == ["append", "read"]
    assert rekey.state(session, s.policy)["state"] == rekey.UNDO_PENDING
    drop = rekey.drop_undo(session, s.policy, "admin")
    params = json.loads(drop.parameters)
    assert str(drop.host_id) == str(s.nas.id)
    assert params == {**params, "action": "rekey_drop_undo", "client": str(s.host.id)}
    results.record_result(session, s.nas.id, _result(drop, removed=True, files=11))
    assert rekey.state(session, s.policy)["state"] == rekey.DONE


def test_a_failed_rekey_can_start_again_and_resume(session, sent, loaded):
    s = _setup(session)
    _ready(session, s, signed=False)
    rekey.start(session, s.policy, jobs.now())
    s.policy.storage_acked_version = s.policy.config_version
    rekey.tick(session, s.policy)
    run = _run(session, rekey.REKEY)
    assert (
        release.release_answer(session, str(s.host.id), str(run.id))["sign_keys"] == []
    )
    results.record_result(session, s.host.id, _result(run, "incomplete", failed=2))
    assert rekey.state(session, s.policy)["state"] == rekey.FAILED
    assert _run(session, rekey.CHECK) is None
    rekey.start(session, s.policy, jobs.now())
    assert rekey.state(session, s.policy)["state"] == rekey.WAITING


def test_the_undo_journal_needs_a_good_read_back(session, sent, loaded):
    s = _setup(session)
    _ready(session, s)
    with pytest.raises(rekey.RekeyRefused) as early:
        rekey.drop_undo(session, s.policy, "admin")
    assert early.value.code == "not_checked"
    s.policy.rekey_requested_at = s.policy.rekey_checked_at = jobs.now()
    drop = rekey.drop_undo(session, s.policy, "admin")
    results.record_result(session, s.nas.id, _result(drop, "failed"))
    assert rekey.state(session, s.policy)["state"] == rekey.DROP_FAILED
    assert s.policy.rekey_undo_dropped_at is None


def test_a_rekey_check_with_no_pq_key_is_refused(session, sent, loaded, monkeypatch):
    s = _setup(session)
    _ready(session, s)
    monkeypatch.setattr(release.backup_keys_read, "secret_keys",
                        lambda policy, db=None: [OLD_SECRET])  # fmt: skip
    check = jobs._queue(  # pylint: disable=protected-access
        session, s.policy, s.host.id, rekey.CHECK, jobs.CommandType.BACKUP_RUN,
        {"policy_id": str(s.policy.id), "action": "verify", "needs_key": True}, "t",
    )  # fmt: skip
    with pytest.raises(release.KeyRefused) as refused:
        release.release(session, str(s.host.id), str(check.id))
    assert refused.value.status == 409


def test_the_api_steps(session, sent, loaded):
    from types import SimpleNamespace  # noqa: PLC0415

    from fastapi import HTTPException  # noqa: PLC0415

    from backend.api import backups_rekey as api  # noqa: PLC0415

    admin = SimpleNamespace(id=1, userid="admin@example.com", has_role=lambda _r: True)
    viewer = SimpleNamespace(id=2, userid="v@example.com", has_role=lambda _r: False)
    s = _setup(session)
    assert api.rekey_state(str(s.host.id), session, admin)["reason"] == "not_encrypted"
    with pytest.raises(HTTPException) as hidden:
        api.rekey_state(str(s.host.id), session, viewer)
    assert hidden.value.status_code == 403
    with pytest.raises(HTTPException) as refused:
        api.rekey_start(str(s.host.id), session, admin)
    assert refused.value.status_code == 409
    _ready(session, s)
    with pytest.raises(HTTPException) as denied:
        api.rekey_start(str(s.host.id), session, viewer)
    assert denied.value.status_code == 403
    assert (
        api.rekey_preview(str(s.host.id), session, admin)["state"] == rekey.PREVIEWING
    )
    with pytest.raises(HTTPException) as busy:
        api.rekey_start(str(s.host.id), session, admin)
    assert busy.value.status_code == 409
    with pytest.raises(HTTPException) as early:
        api.rekey_drop_undo(str(s.host.id), session, admin)
    assert early.value.status_code == 409


def test_a_dual_signed_snapshot_names_its_openpgp_signer():
    """restate 5.4 reports the post-quantum key as ``signer`` (the last it
    signed with); the Signing panel names the target's OpenPGP key."""
    dual = {"signer": "00AA" * 10, "signatures": [
        {"file": "index.sig", "kind": "openpgp", "signer": "B" * 40},
        {"file": "index.sig.pq", "kind": "post_quantum", "signer": "00AA" * 10}]}  # fmt: skip
    assert signing.signer_of(dual) == "B" * 40
    assert signing.signer_of({"signer": "C" * 40}) == "C" * 40
    assert signing.signer_of({"signatures": ["x"], "signer": ""}) is None


# --- restate 6.0: what the proxy staged, put in place on the storage host ---


def _staged_rekey(session, s):
    _ready(session, s)
    rekey.start(session, s.policy, jobs.now())
    s.policy.storage_acked_version = s.policy.config_version
    rekey.tick(session, s.policy)
    run = _run(session, rekey.REKEY)
    results.record_result(session, s.host.id, _result(run, files=11, staged=11))
    return run


def test_a_staged_rekey_is_applied_on_the_storage_host_then_read_back(
    session, sent, loaded
):
    s = _setup(session)
    _staged_rekey(session, s)
    assert _run(session, rekey.CHECK) is None  # not before the apply
    apply = _run(session, rekey.APPLY)
    params = json.loads(apply.parameters)
    assert str(apply.host_id) == str(s.nas.id)
    assert params == {**params, "policy_id": str(s.policy.id),
                      "action": "rekey_apply", "client": str(s.host.id)}  # fmt: skip
    assert rekey.state(session, s.policy)["state"] == rekey.APPLYING
    assert rekey.tick(session, s.policy) is False
    results.record_result(session, s.nas.id, _result(
        apply, files=11, already=0, failed=0, stopped=False, pruned=0))  # fmt: skip
    view = rekey.state(session, s.policy)
    assert view["state"] == rekey.CHECKING
    assert view["apply"]["result"]["files"] == 11
    assert view["rekey"]["result"]["staged"] == 11
    check = _run(session, rekey.CHECK)
    assert json.loads(check.parameters)["action"] == "verify"


def test_a_partial_apply_is_reported_never_silent(session, sent, loaded):
    s = _setup(session)
    _staged_rekey(session, s)
    apply = _run(session, rekey.APPLY)
    # restate exits 3 when a file was refused (changed since staged) ...
    results.record_result(session, s.nas.id, _result(
        apply, "incomplete", files=10, failed=1, stopped=False))  # fmt: skip
    view = rekey.state(session, s.policy)
    assert view["state"] == rekey.APPLY_FAILED
    assert view["apply"]["result"]["failed"] == 1
    assert _run(session, rekey.CHECK) is None
    session.commit()  # as record_result's caller does
    # ... and a result that says ok but counts a failure is not taken as ok.
    rekey.start(session, s.policy, jobs.now())
    s.policy.storage_acked_version = s.policy.config_version
    assert rekey.tick(session, s.policy) is True
    results.record_result(session, s.host.id,
                          _result(_run(session, rekey.REKEY), files=1, staged=1))  # fmt: skip
    again = _run(session, rekey.APPLY)
    results.record_result(session, s.nas.id, _result(again, files=0, failed=1))
    assert again.status == "incomplete"
    assert rekey.state(session, s.policy)["state"] == rekey.APPLY_FAILED
    # A boolean is not a count.
    assert (
        rekey._count({"failed": True}, "failed") == 0
    )  # pylint: disable=protected-access


def test_a_stopped_apply_is_not_done(session, sent, loaded):
    s = _setup(session)
    _staged_rekey(session, s)
    apply = _run(session, rekey.APPLY)
    results.record_result(session, s.nas.id, _result(apply, files=3, stopped=True))
    assert rekey.state(session, s.policy)["state"] == rekey.APPLY_FAILED
    assert _run(session, rekey.CHECK) is None


def test_a_rekey_with_nothing_staged_goes_straight_to_the_read_back(
    session, sent, loaded
):
    s = _setup(session)
    _ready(session, s)
    rekey.start(session, s.policy, jobs.now())
    s.policy.storage_acked_version = s.policy.config_version
    rekey.tick(session, s.policy)
    run = _run(session, rekey.REKEY)
    results.record_result(session, s.host.id, _result(run, files=4, staged=0))
    assert _run(session, rekey.APPLY) is None
    assert rekey.state(session, s.policy)["state"] == rekey.CHECKING


def test_a_staged_rekey_with_no_storage_host_fails_out_loud(
    session, sent, loaded, monkeypatch
):
    s = _setup(session)
    monkeypatch.setattr(rekey.jobs, "storage_host", lambda _db, _target: None)
    run = _staged_rekey(session, s)
    assert run.status == "failed" and "has no storage host" in run.message
    assert _run(session, rekey.APPLY) is None
    assert rekey.state(session, s.policy)["state"] == rekey.FAILED


def test_the_pq_file_ability_is_kept_and_resends_the_configure(session):
    s = _setup(session)
    before = s.policy.config_version
    reply.store_abilities(s.policy, [signing.DUAL])
    after_dual = s.policy.config_version
    assert after_dual == before + 1
    reply.store_abilities(s.policy, [signing.DUAL, signing.PQ_FILE])
    assert signing.PQ_FILE in jobs.abilities(s.policy)
    assert s.policy.config_version == after_dual + 1  # the key goes out now
    jobs.store_storage_abilities(s.policy, [signing.DUAL, signing.PQ_FILE])
    assert signing.PQ_FILE in jobs.storage_abilities(s.policy)
