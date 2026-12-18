# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The audit log's hash chain (ROADMAP 28.5): sealing, and verification that
finds an edited row, a deleted row, rows put in another order, and a forged
seal, while a pruned prefix (retention) and a rotated key are not mistaken
for tampering."""

from datetime import datetime, timedelta, timezone

from backend.persistence.models import AuditLog
from backend.services import audit_chain
from backend.services.audit_service import ActionType, AuditService, EntityType


def _write(db_session, count=6):
    base = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=10)
    rows = []
    for index in range(count):
        entry = AuditService.log(
            db=db_session,
            action_type=ActionType.UPDATE,
            entity_type=EntityType.USER,
            description=f"change {index}",
            username="ops@example.com",
            details={"n": index, "nested": {"b": 2, "a": 1}},
        )
        # Distinct, ordered timestamps (the sealer seals oldest first)
        entry.timestamp = base + timedelta(seconds=index)
        rows.append(entry)
    db_session.commit()
    return rows


def _sealed(db_session, count=6):
    _write(db_session, count)
    assert audit_chain.seal_pending(db_session) == count
    return db_session.query(AuditLog).order_by(AuditLog.chain_seq.asc()).all()


def _report(db_session):
    db_session.expire_all()
    return audit_chain.verify_chain(db_session, keyring={})


def test_a_sealed_chain_verifies(db_session):
    rows = _sealed(db_session)
    assert [row.chain_seq for row in rows] == [1, 2, 3, 4, 5, 6]
    assert rows[0].chain_prev == audit_chain.GENESIS
    assert all(rows[i].chain_prev == rows[i - 1].chain_hash for i in range(1, 6))
    report = _report(db_session)
    assert report["valid"] is True
    assert report["verified"] == report["sealed"] == 6
    assert report["head_seq"] == 6 and report["head_hash"] == rows[-1].chain_hash
    assert report["unsealed"] == 0


def test_new_rows_continue_the_chain(db_session):
    _sealed(db_session, 3)
    _write(db_session, 2)
    assert audit_chain.seal_pending(db_session) == 2
    report = _report(db_session)
    assert report["valid"] is True and report["head_seq"] == 5


def test_unsealed_rows_are_counted(db_session):
    _write(db_session, 2)
    report = _report(db_session)
    assert report["unsealed"] == 2 and report["sealed"] == 0 and report["valid"]


def test_an_edited_row_is_found(db_session):
    rows = _sealed(db_session)
    rows[2].description = "nothing to see here"
    db_session.commit()
    report = _report(db_session)
    assert report["valid"] is False
    assert [item["seq"] for item in report["edited"]] == [3]


def test_an_edit_to_any_column_is_found(db_session):
    rows = _sealed(db_session)
    rows[1].ip_address = "203.0.113.9"
    rows[4].details = {"n": 4, "nested": {"a": 1, "b": 3}}
    db_session.commit()
    report = _report(db_session)
    assert {item["seq"] for item in report["edited"]} == {2, 5}


def test_a_deleted_row_is_found(db_session):
    rows = _sealed(db_session)
    db_session.delete(rows[3])
    db_session.commit()
    report = _report(db_session)
    assert report["valid"] is False
    assert report["gaps"] == [[4, 4]]
    assert report["broken_links"] == [5]


def test_rows_put_in_another_order_are_found(db_session):
    rows = _sealed(db_session)
    second, third = rows[1], rows[2]
    second.chain_seq, third.chain_seq = 1000, 1001
    db_session.commit()
    second.chain_seq, third.chain_seq = 3, 2
    db_session.commit()
    report = _report(db_session)
    assert report["valid"] is False
    assert {item["seq"] for item in report["edited"]} >= {2, 3}


def test_a_reseal_without_the_key_is_found(db_session):
    """Someone who can write the database but not read the JWT secret
    cannot repair the chain after an edit."""
    rows = _sealed(db_session)
    rows[2].description = "forged"
    forged_key = audit_chain.chain_key("not the server's secret")
    rows[2].chain_hash = audit_chain.seal_value(
        forged_key,
        rows[2].chain_seq,
        rows[2].chain_prev,
        audit_chain.row_digest(rows[2]),
    )
    db_session.commit()
    report = _report(db_session)
    assert report["valid"] is False
    assert [item["seq"] for item in report["edited"]] == [3]


def test_a_pruned_prefix_is_not_tampering(db_session):
    """Retention that removes the oldest rows leaves a chain that still
    verifies from its oldest remaining row."""
    rows = _sealed(db_session)
    for row in rows[:2]:
        db_session.delete(row)
    db_session.commit()
    report = _report(db_session)
    assert report["valid"] is True
    assert report["first_seq"] == 3 and report["verified"] == 4


def test_rows_sealed_under_another_key_are_counted_not_judged(db_session):
    _sealed(db_session, 3)
    report = audit_chain.verify_chain(db_session, secret="a rotated secret", keyring={})
    assert report["unknown_key_count"] == 3 and report["verified"] == 0
    assert report["valid"] is True


def test_the_key_never_reaches_the_rows(db_session):
    rows = _sealed(db_session, 1)
    key = audit_chain.chain_key()
    assert rows[0].chain_key == audit_chain.key_id(key)
    assert key.hex() not in (rows[0].chain_key, rows[0].chain_hash)


def test_a_pass_seals_and_logs_the_head(db_session, caplog, monkeypatch):
    _write(db_session, 3)

    def one_database():
        yield ("bootstrap", None, db_session)

    monkeypatch.setattr(
        "backend.persistence.partitions.iter_host_databases", one_database
    )
    monkeypatch.setattr(db_session, "close", lambda: None)
    monkeypatch.setattr(
        "backend.services.audit_chain_keys.remember", lambda *_a, **_k: False
    )
    with caplog.at_level("INFO", logger="backend.services.audit_chain"):
        assert audit_chain.run_one_pass() == {"bootstrap": 3}
    assert "Audit chain head (bootstrap): seq 3" in caplog.text
