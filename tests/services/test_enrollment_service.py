# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Tests for the tenant enrollment-token OSS shim + the relocated engine logic.

The token logic moved into the licensed engine (Pro+ relocation, Phase 2).  The
OSS module is now a thin shim, so:
  * shim-contract tests (always run) assert the no-engine behavior -- CRUD raises,
    the registration read degrades to None;
  * behavioral tests run against the REAL compiled engine via the shim, exercising
    generate/validate/list/revoke against an in-memory registry DB.  They skip
    when the ``.so`` isn't importable (pure OSS CI), so they never couple the OSS
    suite to the Pro+ build.
"""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from backend.multitenancy import seam
from backend.services import enrollment_service


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _tenant(db_session, slug="enroll-co"):
    from backend.persistence.models import TENANT_STATUS_ACTIVE, RegistryTenant

    tenant = RegistryTenant(name="Enroll Co", slug=slug, status=TENANT_STATUS_ACTIVE)
    db_session.add(tenant)
    db_session.commit()
    return tenant


# ---------------------------------------------------------------------------
# Shim contract (always runs -- no engine)
# ---------------------------------------------------------------------------


@pytest.fixture
def _no_engine():
    seam.unregister_engine()
    yield
    seam.unregister_engine()


def test_crud_requires_engine(_no_engine):
    with pytest.raises(RuntimeError, match="licensed multi-tenancy engine"):
        enrollment_service.generate_token(MagicMock(), "t-1")
    with pytest.raises(RuntimeError, match="licensed multi-tenancy engine"):
        enrollment_service.list_tokens(MagicMock(), "t-1")
    with pytest.raises(RuntimeError, match="licensed multi-tenancy engine"):
        enrollment_service.revoke_token(MagicMock(), "t-1", "tok")


def test_validate_without_engine_returns_none(_no_engine):
    assert enrollment_service.validate_and_consume(MagicMock(), "sme_x") is None
    assert enrollment_service.validate_and_consume(MagicMock(), "") is None


# ---------------------------------------------------------------------------
# Behavioral against the real compiled engine (skips if the .so is absent)
# ---------------------------------------------------------------------------


@pytest.fixture
def real_engine():
    from tests._engine_loader import require_engine

    mod = require_engine("multitenancy_engine")
    seam.register_engine(MagicMock(), module=mod)
    yield mod
    seam.unregister_engine()


def test_generate_stores_hash_not_plaintext(real_engine, db_session):
    tenant = _tenant(db_session)
    plaintext, row = enrollment_service.generate_token(
        db_session, tenant.id, label="laptops"
    )
    assert plaintext.startswith("sme_")
    secret, fingerprint = enrollment_service.split_token(plaintext)
    # Only the secret is stored (hashed); the fingerprint is this server's
    # post-quantum key, for the agent to pin (ROADMAP 28.23).
    assert row.token_hash == real_engine.hash_token(secret)
    from backend.websocket import pq_link

    assert fingerprint == pq_link.key_sha256()
    assert secret not in (row.token_hash, row.label)
    assert row.label == "laptops"


def test_validate_and_consume_happy_path(real_engine, db_session):
    tenant = _tenant(db_session)
    plaintext, _ = enrollment_service.generate_token(db_session, tenant.id)
    resolved = enrollment_service.validate_and_consume(db_session, plaintext)
    assert resolved["tenant_id"] == str(tenant.id)
    assert resolved["site_id"] is None and resolved["access_group_id"] is None
    tokens = enrollment_service.list_tokens(db_session, tenant.id)
    assert tokens[0].use_count == 1
    assert tokens[0].last_used_at is not None


def test_validate_unknown_token_returns_none(real_engine, db_session):
    _tenant(db_session)
    assert enrollment_service.validate_and_consume(db_session, "sme_nope") is None
    assert enrollment_service.validate_and_consume(db_session, "") is None


def test_revoked_token_is_rejected(real_engine, db_session):
    tenant = _tenant(db_session)
    plaintext, row = enrollment_service.generate_token(db_session, tenant.id)
    assert enrollment_service.revoke_token(db_session, tenant.id, row.id) is True
    assert enrollment_service.validate_and_consume(db_session, plaintext) is None


def test_expired_token_is_rejected(real_engine, db_session):
    tenant = _tenant(db_session)
    plaintext, _ = enrollment_service.generate_token(
        db_session, tenant.id, expires_at=_utcnow() - timedelta(minutes=1)
    )
    assert enrollment_service.validate_and_consume(db_session, plaintext) is None


def test_max_uses_enforced(real_engine, db_session):
    tenant = _tenant(db_session)
    plaintext, _ = enrollment_service.generate_token(db_session, tenant.id, max_uses=1)
    assert enrollment_service.validate_and_consume(db_session, plaintext)[
        "tenant_id"
    ] == str(tenant.id)
    assert enrollment_service.validate_and_consume(db_session, plaintext) is None


def test_no_use_is_lost_when_registrations_overlap(real_engine, db_session):
    """Two registrations at once with one shared token (2026-11-19).  The old
    code read use_count, added one in Python and wrote the result back, so a
    registration that committed in between was overwritten: uses were lost,
    and a token limited to N uses could enroll more than N hosts.  Here the
    other registration lands right after the engine's first statement on the
    token; every accepted use must still be counted."""
    from sqlalchemy import event

    from backend.persistence.models import RegistryEnrollmentToken

    tenant = _tenant(db_session)
    plaintext, row = enrollment_service.generate_token(db_session, tenant.id)
    token_id = row.id
    bind = db_session.get_bind()
    fired = []

    def the_other_registration(_conn, cursor, statement, *_args):
        if not fired and "registry_enrollment_token" in statement:
            fired.append(statement.split()[0])
            cursor.connection.cursor().execute(
                "UPDATE registry_enrollment_token SET use_count = use_count + 1"
            )

    event.listen(bind, "after_cursor_execute", the_other_registration)
    try:
        assert enrollment_service.validate_and_consume(db_session, plaintext)
    finally:
        event.remove(bind, "after_cursor_execute", the_other_registration)
    assert fired, "the engine never touched the token table"
    db_session.expire_all()
    # Ours and the other registration's: both accepted, both counted.
    assert db_session.get(RegistryEnrollmentToken, token_id).use_count == 2


def test_a_registration_queues_for_its_token_before_touching_the_database(real_engine):
    """Registrations with one shared token take turns per server worker
    BEFORE their first statement, so a waiting one holds no database
    connection and PostgreSQL never sees hundreds queued on the token's row
    (2026-11-19: 2,000 agents enrolling at once held connections 10-12 s)."""
    import threading

    session = MagicMock()
    session.execute.return_value.first.return_value = None
    plaintext = "sme_shared-fleet-token"
    lock = real_engine._token_lock(
        real_engine.hash_token(plaintext)
    )  # pylint: disable=protected-access
    done = threading.Event()

    def register():
        enrollment_service.validate_and_consume(session, plaintext)
        done.set()

    with lock:  # another registration with the same token is in progress
        worker = threading.Thread(target=register)
        worker.start()
        assert not done.wait(0.3)
        session.execute.assert_not_called()  # no connection taken while it waits
    assert done.wait(5)
    worker.join(5)
    session.execute.assert_called_once()
    session.commit.assert_called_once()
    assert not lock.locked()


def test_revoke_unknown_returns_false(real_engine, db_session):
    tenant = _tenant(db_session)
    assert enrollment_service.revoke_token(db_session, tenant.id, "no-such-id") is False


def test_token_carries_site_and_access_group(real_engine, db_session):
    """S4: generate_token persists site/access-group and validate_and_consume
    returns them (needs the rebuilt engine that accepts the kwargs)."""
    tenant = _tenant(db_session)
    site = "11111111-1111-1111-1111-111111111111"
    group = "22222222-2222-2222-2222-222222222222"
    plaintext, _ = enrollment_service.generate_token(
        db_session, tenant.id, site_id=site, access_group_id=group
    )
    resolved = enrollment_service.validate_and_consume(db_session, plaintext)
    assert resolved == {
        "tenant_id": str(tenant.id),
        "site_id": site,
        "access_group_id": group,
    }


def test_resolving_takes_no_use_and_consuming_keeps_the_limits(real_engine, db_session):
    """2026-12-01: an enrolled agent sends its token on every start; routing it
    must not use a limited token up, nor refuse it once the token expires.
    The limits apply to new hosts (consume); a revoked token routes nothing."""
    if not hasattr(real_engine, "resolve_token"):
        pytest.skip("the built multitenancy_engine predates resolve_token")
    tenant = _tenant(db_session)
    plaintext, row = enrollment_service.generate_token(
        db_session, tenant.id, max_uses=1
    )
    assert enrollment_service.consume(db_session, plaintext) is True
    assert enrollment_service.consume(db_session, plaintext) is False  # used up
    for _ in range(3):
        assert enrollment_service.resolve(db_session, plaintext)["tenant_id"] == str(
            tenant.id
        )
    db_session.expire_all()
    assert enrollment_service.list_tokens(db_session, tenant.id)[0].use_count == 1
    expired, _ = enrollment_service.generate_token(
        db_session, tenant.id, expires_at=_utcnow() - timedelta(minutes=1)
    )
    assert enrollment_service.resolve(db_session, expired)["tenant_id"] == str(
        tenant.id
    )
    assert enrollment_service.consume(db_session, expired) is False
    assert enrollment_service.revoke_token(db_session, tenant.id, row.id) is True
    assert enrollment_service.resolve(db_session, plaintext) is None
    assert enrollment_service.resolve(db_session, "sme_nope") is None


# ---------------------------------------------------------------------------
# The post-quantum key fingerprint a token carries (ROADMAP 28.23)
# ---------------------------------------------------------------------------

_FP = "ab" * 32


@pytest.mark.parametrize(
    "text, expected",
    [
        (f"sme_abc.pq1.{_FP}", ("sme_abc", _FP)),
        (f"sme_abc.pq1.{_FP.upper()}", ("sme_abc", _FP)),
        ("sme_abc", ("sme_abc", None)),
        # A damaged fingerprint is never pinned; the secret still works.
        ("sme_abc.pq1.nothex", ("sme_abc", None)),
        (f"sme_abc.pq1.{_FP[:-2]}", ("sme_abc", None)),
        ("", ("", None)),
    ],
)
def test_split_token(text, expected):
    assert enrollment_service.split_token(text) == expected


def test_lookups_use_only_the_secret(monkeypatch):
    seen = []
    fake = MagicMock()
    fake.validate_and_consume.side_effect = lambda s, p: seen.append(p) or {"t": 1}
    fake.resolve_token.side_effect = lambda s, p: seen.append(p) or {"t": 1}
    fake.consume_token.side_effect = lambda s, p: seen.append(p) or True
    monkeypatch.setattr(seam, "engine_module", lambda: fake)
    token = f"sme_abc.pq1.{_FP}"
    enrollment_service.validate_and_consume(None, token)
    enrollment_service.resolve(None, token)
    enrollment_service.consume(None, token)
    # An older agent sends the whole string; a bare secret still works too.
    enrollment_service.resolve(None, "sme_abc")
    assert seen == ["sme_abc"] * 4


def test_no_fingerprint_without_a_post_quantum_key(monkeypatch):
    from backend.websocket import pq_link

    fake = MagicMock()
    fake.generate_token.return_value = ("sme_abc", "row")
    monkeypatch.setattr(seam, "engine_module", lambda: fake)
    monkeypatch.setattr(pq_link, "key_sha256", lambda: None)
    assert enrollment_service.generate_token(None, "t-1") == ("sme_abc", "row")
    monkeypatch.setattr(pq_link, "key_sha256", lambda: _FP)
    assert enrollment_service.generate_token(None, "t-1") == (
        f"sme_abc.pq1.{_FP}",
        "row",
    )
