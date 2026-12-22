# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""passkey_service: the relying party comes from configuration only, the
challenges are single use, short lived and bound, and the ceremonies refuse
a wrong origin, a wrong RP ID, a missing user verification and a counter
that went backwards (a cloned key)."""

# pylint: disable=missing-function-docstring,redefined-outer-name

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.persistence.models import (
    PURPOSE_PASSWORDLESS,
    PURPOSE_REGISTER,
    PURPOSE_SECOND_FACTOR,
    User,
    UserPasskey,
    UserPasskeyPreference,
    WebAuthnChallenge,
)
from backend.services import passkey_service as ps
from tests.passkey_soft_authenticator import SoftAuthenticator

ORIGIN = "https://console.example.test"


@pytest.fixture
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'ps.db'}")
    User.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            UserPasskey.__table__,
            WebAuthnChallenge.__table__,
            UserPasskeyPreference.__table__,
        ],
    )
    session = sessionmaker(bind=engine, autoflush=False)()
    with patch.object(ps, "_console_base_url", return_value=ORIGIN):
        yield session
    session.close()
    engine.dispose()


def _user(db, userid="pk@example.com"):
    user = User(id=uuid.uuid4(), userid=userid, active=True, first_name="Pat")
    db.add(user)
    db.commit()
    return user


@pytest.mark.parametrize(
    "url,rp_id,origin,problem",
    [
        ("https://Console.Example.test", "console.example.test", ORIGIN, None),
        (
            "https://c.example.test:8443/",
            "c.example.test",
            "https://c.example.test:8443",
            None,
        ),
        ("http://localhost:3000", "localhost", "http://localhost:3000", None),
        ("http://console.example.test", "console.example.test", None, "not_https"),
        ("https://192.0.2.4", "192.0.2.4", None, "ip_address"),
        ("https://[2001:db8::1]", "2001:db8::1", None, "ip_address"),
        ("https://", "", None, "no_host"),
    ],
)
def test_relying_party_comes_from_the_configured_address(url, rp_id, origin, problem):
    with patch.object(ps, "_console_base_url", return_value=url):
        party = ps.relying_party()
    assert party.rp_id == rp_id
    assert party.problem == problem
    assert party.secure is (problem is None)
    if origin:
        assert party.origin == origin


def test_unavailable_relying_party_refuses_every_ceremony(db):
    user = _user(db)
    with patch.object(ps, "_console_base_url", return_value="http://10.0.0.1"):
        with pytest.raises(ps.PasskeyError) as caught:
            ps.registration_options(db, user, "SysManage")
    assert caught.value.reason == "unavailable"


def test_challenges_are_single_use_and_bound(db):
    user = _user(db)
    row, raw = ps.issue_challenge(db, PURPOSE_SECOND_FACTOR, user.id, "jti-1")
    db.commit()
    for wrong in (
        {"purpose": PURPOSE_REGISTER, "user_id": user.id, "pending_jti": "jti-1"},
        {
            "purpose": PURPOSE_SECOND_FACTOR,
            "user_id": uuid.uuid4(),
            "pending_jti": "jti-1",
        },
        {"purpose": PURPOSE_SECOND_FACTOR, "user_id": user.id, "pending_jti": "jti-2"},
        {"purpose": PURPOSE_SECOND_FACTOR, "user_id": None},
    ):
        with pytest.raises(ps.PasskeyError):
            ps.claim_challenge(db, str(row.id), **wrong)
    assert (
        ps.claim_challenge(db, str(row.id), PURPOSE_SECOND_FACTOR, user.id, "jti-1")
        == raw
    )
    with pytest.raises(ps.PasskeyError):
        ps.claim_challenge(db, str(row.id), PURPOSE_SECOND_FACTOR, user.id, "jti-1")


def test_expired_and_malformed_challenges_are_refused(db):
    row, _ = ps.issue_challenge(db, PURPOSE_PASSWORDLESS)
    row.expires_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()
    for challenge_id in (str(row.id), "not-a-uuid", None):
        with pytest.raises(ps.PasskeyError) as caught:
            ps.claim_challenge(db, challenge_id, PURPOSE_PASSWORDLESS)
        assert caught.value.reason == "challenge"


def test_old_challenges_are_purged_and_anonymous_ones_capped(db):
    stale, _ = ps.issue_challenge(db, PURPOSE_PASSWORDLESS)
    stale.expires_at = datetime.utcnow() - timedelta(hours=2)
    db.commit()
    ps.issue_challenge(db, PURPOSE_PASSWORDLESS)
    db.commit()
    assert db.query(WebAuthnChallenge).count() == 1
    with patch.object(ps, "MAX_LIVE_ANONYMOUS_CHALLENGES", 1):
        with pytest.raises(ps.PasskeyError) as caught:
            ps.issue_challenge(db, PURPOSE_PASSWORDLESS)
    assert caught.value.reason == "busy"


def _registered(db, user, authenticator=None, name="Key"):
    authenticator = authenticator or SoftAuthenticator(ORIGIN)
    challenge_id, options = ps.registration_options(db, user, "SysManage")
    passkey = ps.verify_registration(
        db, user, challenge_id, authenticator.create(options), name
    )
    db.commit()
    return authenticator, passkey


def test_registration_records_the_credential(db):
    user = _user(db)
    challenge_id, options = ps.registration_options(db, user, "SysManage")
    assert options["user"]["displayName"] == "Pat"
    assert options["excludeCredentials"] == []
    _, passkey = _registered(db, user)
    assert passkey.attestation_format == "none"
    assert passkey.aaguid == "00000000-0000-0000-0000-000000000000"
    assert passkey.discoverable is True and passkey.backup_eligible is False
    _, second = ps.registration_options(db, user, "SysManage")
    assert len(second["excludeCredentials"]) == 1
    assert challenge_id


def test_the_same_credential_cannot_be_registered_twice(db):
    user = _user(db)
    authenticator, _ = _registered(db, user)
    challenge_id, options = ps.registration_options(db, user, "SysManage")
    with pytest.raises(ps.PasskeyError) as caught:
        ps.verify_registration(
            db, user, challenge_id, authenticator.create(options), "x"
        )
    assert caught.value.reason == "duplicate"


@pytest.mark.parametrize("bad", [None, "", "   ", "\n\t"])
def test_names_must_be_printable(bad):
    with pytest.raises(ps.PasskeyError):
        ps.clean_name(bad)


def test_names_are_trimmed_and_capped():
    assert ps.clean_name("  a\x00b ") == "ab"
    assert len(ps.clean_name("x" * 500)) == ps.NAME_MAX


def _assert(db, user, authenticator, passkey, **kwargs):
    challenge_id, options = ps.authentication_options(
        db, PURPOSE_SECOND_FACTOR, user=user, pending_jti="j"
    )
    expected = ps.claim_challenge(db, challenge_id, PURPOSE_SECOND_FACTOR, user.id, "j")
    parsed, found = ps.find_credential(db, authenticator.get(options, **kwargs))
    assert found.id == passkey.id
    ps.verify_assertion(db, parsed, found, expected)
    db.commit()
    return found


def test_assertions_move_the_counter_and_spot_a_clone(db):
    user = _user(db)
    authenticator, passkey = _registered(db, user)
    assert _assert(db, user, authenticator, passkey).sign_count == 1
    assert _assert(db, user, authenticator, passkey, counter=7).sign_count == 7
    with pytest.raises(ps.PasskeyCloned) as caught:
        _assert(db, user, authenticator, passkey, counter=7)
    assert (caught.value.stored, caught.value.received) == (7, 7)
    ps.disable_cloned(db, passkey)
    db.commit()
    with pytest.raises(ps.PasskeyError) as refused:
        ps.find_credential(db, authenticator.get({"challenge": "AA", "rpId": "x"}))
    assert refused.value.reason == "disabled"
    assert ps.has_passkey(db, user.id) is False
    assert ps.has_any_passkey(db, user.id) is True


def test_a_key_without_a_counter_is_accepted(db):
    user = _user(db)
    authenticator, passkey = _registered(db, user)
    # Synced passkeys report 0 every time; that is not a clone.
    assert _assert(db, user, authenticator, passkey, counter=0).sign_count == 0
    assert _assert(db, user, authenticator, passkey, counter=0).sign_count == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"origin": "https://console.example.test.evil.invalid"},
        {"origin": "http://console.example.test"},
        {"rp_id": "example.test"},
    ],
)
def test_wrong_origin_or_rp_id_is_refused(db, kwargs):
    user = _user(db)
    authenticator, passkey = _registered(db, user)
    with pytest.raises(ps.PasskeyError) as caught:
        _assert(db, user, authenticator, passkey, **kwargs)
    assert caught.value.reason == "invalid"


def test_user_verification_is_required_to_sign_in(db):
    user = _user(db)
    authenticator, passkey = _registered(db, user)
    authenticator.user_verified = False
    with pytest.raises(ps.PasskeyError):
        _assert(db, user, authenticator, passkey)


def test_unknown_and_malformed_credentials(db):
    with pytest.raises(ps.PasskeyError) as unknown:
        ps.find_credential(
            db, SoftAuthenticator(ORIGIN).get({"challenge": "AA", "rpId": "x"})
        )
    assert unknown.value.reason == "unknown"
    for bad in ("text", {"id": 1}):
        with pytest.raises(ps.PasskeyError) as caught:
            ps.find_credential(db, bad)
        assert caught.value.reason == "invalid"


def test_user_handle_must_be_the_accounts():
    user = SimpleNamespace(id=uuid.uuid4())
    other = SimpleNamespace(id=uuid.uuid4())
    parsed = SimpleNamespace(response=SimpleNamespace(user_handle=user.id.bytes))
    assert ps.user_handle_matches(parsed, user) is True
    assert ps.user_handle_matches(parsed, other) is False
    none = SimpleNamespace(response=SimpleNamespace(user_handle=None))
    assert ps.user_handle_matches(none, other) is True


def test_discoverable_reads_cred_props_only_when_well_formed():
    assert (
        ps._discoverable({"clientExtensionResults": {"credProps": {"rk": False}}})
        is False
    )  # pylint: disable=protected-access
    assert (
        ps._discoverable({"clientExtensionResults": "x"}) is None
    )  # pylint: disable=protected-access
    assert ps._discoverable({}) is None  # pylint: disable=protected-access


def test_without_the_library_passkeys_are_unavailable_not_broken(db):
    with patch.object(ps, "webauthn", None):
        party = ps.relying_party()
        assert party.problem == "library_missing" and party.secure is False
        with pytest.raises(ps.PasskeyError) as caught:
            ps.find_credential(db, {"id": "x"})
    assert caught.value.reason == "unavailable"
