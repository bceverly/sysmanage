# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Audit chain decisions of 2026-12-18 (ROADMAP 28.5): retention writes a
signed "pruned up to here" marker and verification accepts the chain from
it on (a gap or prefix a valid marker names is pruned, not tampering; an
unmarked or forged one is still found); and retired seal keys are kept for
verification only, so seals made before a JWT secret rotation still verify
and the sealer never uses an old key."""

# pylint: disable=redefined-outer-name

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from backend.persistence.models import AuditChainMarker, AuditLog
from backend.services import audit_chain, audit_chain_keys, audit_chain_markers
from backend.services.audit_service import ActionType, AuditService, EntityType


def _sealed(db_session, count=8):
    base = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=10)
    for index in range(count):
        entry = AuditService.log(
            db=db_session,
            action_type=ActionType.UPDATE,
            entity_type=EntityType.USER,
            description=f"change {index}",
            username="ops@example.com",
        )
        entry.timestamp = base + timedelta(seconds=index)
    db_session.commit()
    audit_chain.seal_pending(db_session)
    return db_session.query(AuditLog).order_by(AuditLog.chain_seq.asc()).all()


def _prune(db_session, rows, reason="Retention policy 'old'"):
    marker = audit_chain_markers.record_prune(db_session, rows, reason)
    for row in rows:
        db_session.delete(row)
    db_session.commit()
    return marker


def _report(db_session, **kwargs):
    db_session.expire_all()
    kwargs.setdefault("keyring", {})
    return audit_chain.verify_chain(db_session, **kwargs)


def test_runs_group_consecutive_sealed_rows(db_session):
    rows = _sealed(db_session)
    found = audit_chain_markers.runs([rows[0], rows[1], rows[4], rows[2]])
    assert found == [[1, 3, rows[2].chain_hash], [5, 5, rows[4].chain_hash]]


def test_a_marked_prefix_is_pruned_not_tampering(db_session):
    rows = _sealed(db_session)
    marker = _prune(db_session, rows[:3])
    assert marker.through_seq == 3 and marker.pruned_count == 3
    report = _report(db_session)
    assert report["valid"] is True
    assert report["pruned_prefix_through"] == 3 and report["pruned"] == 3
    assert report["markers"] == 1 and report["unmarked_prefix"] is None


def test_a_marked_middle_prune_is_accepted(db_session):
    """A policy filtered by type deletes rows in the middle of the chain."""
    rows = _sealed(db_session)
    _prune(db_session, [rows[2], rows[3], rows[6]])
    report = _report(db_session)
    assert report["valid"] is True
    assert report["gap_count"] == 0 and report["broken_link_count"] == 0
    assert report["pruned"] == 3 and report["verified"] == 5


def test_two_prunes_side_by_side_cover_one_gap(db_session):
    rows = _sealed(db_session)
    _prune(db_session, [rows[2]])
    _prune(db_session, [rows[3], rows[4]])
    report = _report(db_session)
    assert report["valid"] is True and report["pruned"] == 3


def test_an_unmarked_deletion_after_a_prune_is_still_a_gap(db_session):
    rows = _sealed(db_session)
    _prune(db_session, rows[:2])
    db_session.delete(rows[5])  # no marker: an attacker, not retention
    db_session.commit()
    report = _report(db_session)
    assert report["valid"] is False
    assert report["gaps"] == [[6, 6]]


def test_deleting_the_oldest_rows_past_a_marker_is_a_gap(db_session):
    rows = _sealed(db_session)
    _prune(db_session, rows[:2])
    for row in rows[2:4]:  # rows 3-4, after the marked prefix, no marker
        db_session.delete(row)
    db_session.commit()
    report = _report(db_session)
    assert report["valid"] is False
    assert report["gaps"] == [[3, 4]]


def test_an_unmarked_prefix_without_markers_is_reported_not_judged(db_session):
    """Retention that ran before markers existed."""
    rows = _sealed(db_session)
    for row in rows[:2]:
        db_session.delete(row)
    db_session.commit()
    report = _report(db_session)
    assert report["valid"] is True
    assert report["unmarked_prefix"] == [1, 2]


def test_a_forged_marker_is_found(db_session):
    rows = _sealed(db_session)
    marker = _prune(db_session, [rows[4]])
    marker.ranges = [[5, 6, rows[5].chain_hash]]  # widen it without the key
    db_session.delete(rows[5])
    db_session.commit()
    report = _report(db_session)
    assert report["valid"] is False and report["forged_markers"] == 1


def test_a_marker_whose_next_row_does_not_link_is_a_gap(db_session):
    rows = _sealed(db_session)
    _prune(db_session, [rows[3]])
    rows[4].chain_prev = "f" * 64
    db_session.commit()
    report = _report(db_session)
    assert report["valid"] is False
    assert report["gap_count"] == 1


def test_unsealed_rows_need_no_marker(db_session):
    entry = AuditService.log(
        db=db_session,
        action_type=ActionType.UPDATE,
        entity_type=EntityType.USER,
        description="not sealed yet",
    )
    db_session.commit()
    assert audit_chain_markers.record_prune(db_session, [entry]) is None
    assert db_session.query(AuditChainMarker).count() == 0


# ---- retired keys -----------------------------------------------------------


@pytest.fixture
def keyring_file(tmp_path, monkeypatch):
    path = str(tmp_path / "audit-chain-keys.json")
    monkeypatch.setattr(audit_chain_keys, "keyring_path", lambda: path)
    monkeypatch.setattr(audit_chain_keys, "_remembered", set())
    return path


def test_the_sealer_remembers_its_key_once(keyring_file):
    key = audit_chain.chain_key("secret one")
    kid = audit_chain.key_id(key)
    assert audit_chain_keys.remember(kid, key) is True
    assert audit_chain_keys.remember(kid, key) is False
    assert audit_chain_keys.load_keyring() == {kid: key}
    assert oct(os.stat(keyring_file).st_mode & 0o777) == "0o600"
    with open(keyring_file, encoding="utf-8") as handle:
        assert "secret one" not in handle.read()


def test_seals_from_before_a_rotation_still_verify(db_session, keyring_file):
    rows = _sealed(db_session, 4)
    old = audit_chain.chain_key()
    audit_chain_keys.remember(audit_chain.key_id(old), old)
    report = audit_chain.verify_chain(
        db_session, secret="the rotated secret", keyring=None
    )
    assert report["valid"] is True
    assert report["verified"] == report["verified_retired"] == len(rows)
    assert report["unknown_key_count"] == 0


def test_without_the_keyring_old_seals_are_unknown(db_session, keyring_file):
    _sealed(db_session, 3)
    report = audit_chain.verify_chain(db_session, secret="the rotated secret")
    assert report["unknown_key_count"] == 3 and report["verified"] == 0


def test_a_retired_key_never_seals(db_session, keyring_file, monkeypatch):
    old = audit_chain.chain_key("the old secret")
    audit_chain_keys.remember(audit_chain.key_id(old), old)
    rows = _sealed(db_session, 2)
    current = audit_chain.key_id(audit_chain.chain_key())
    assert {row.chain_key for row in rows} == {current}
    assert audit_chain.key_id(old) != current


def test_an_edited_row_under_a_retired_key_is_found(db_session, keyring_file):
    rows = _sealed(db_session, 3)
    old = audit_chain.chain_key()
    audit_chain_keys.remember(audit_chain.key_id(old), old)
    rows[1].description = "rewritten"
    db_session.commit()
    db_session.expire_all()
    report = audit_chain.verify_chain(db_session, secret="the rotated secret")
    assert report["valid"] is False
    assert [item["seq"] for item in report["edited"]] == [2]


def test_markers_signed_by_a_retired_key_verify(db_session, keyring_file):
    rows = _sealed(db_session)
    _prune(db_session, rows[:2])
    old = audit_chain.chain_key()
    audit_chain_keys.remember(audit_chain.key_id(old), old)
    db_session.expire_all()
    report = audit_chain.verify_chain(db_session, secret="the rotated secret")
    assert report["valid"] is True and report["markers"] == 1


def test_an_unreadable_keyring_is_empty(keyring_file):
    with open(keyring_file, "w", encoding="utf-8") as handle:
        handle.write("{not json")
    assert audit_chain_keys.load_keyring() == {}
    with open(keyring_file, "w", encoding="utf-8") as handle:
        json.dump({"keys": {"abc": "zz"}}, handle)
    assert audit_chain_keys.load_keyring() == {}


def test_an_unwritable_keyring_does_not_stop_sealing(tmp_path, monkeypatch):
    target = str(tmp_path / "missing-dir" / "keys.json")
    monkeypatch.setattr(audit_chain_keys, "_remembered", set())
    key = audit_chain.chain_key("x")
    assert audit_chain_keys.remember("kid", key, path=target) is False


def test_the_keyring_path_follows_the_configuration(monkeypatch):
    monkeypatch.setattr(
        "backend.config.config.get_config",
        lambda: {"security": {"audit_chain_keyring": "/srv/keys.json"}},
    )
    assert audit_chain_keys.keyring_path() == "/srv/keys.json"
    monkeypatch.setattr("backend.config.config.get_config", lambda: {})
    assert audit_chain_keys.keyring_path().endswith("audit-chain-keys.json")
