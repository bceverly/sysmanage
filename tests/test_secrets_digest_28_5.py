# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""No secret in the database in clear, second pass (ROADMAP 28.5, 2026-12-20):
the agent's host token, registration keys and child auto-approve tokens are
kept as digests, notification channel settings are encrypted, the q166
migration converts existing rows, every log record is redacted when it is
made, and scripts/check_secret_logging.py catches a secret written to a log."""

# pylint: disable=redefined-outer-name,protected-access

import importlib.util
import logging
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext

from backend.persistence import models
from backend.security import agent_identity, at_rest, host_credential, secret_digest
from backend.utils import log_redaction

ROOT = Path(__file__).resolve().parents[1]
SECURITY = {"jwt_secret": "a-test-jwt-secret-for-q166"}


def _load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Digests
# ---------------------------------------------------------------------------


class TestSecretDigest:
    def test_a_value_matches_its_digest_and_nothing_else(self):
        stored = secret_digest.digest("tok-1")
        assert stored.startswith("sha256$") and "tok-1" not in stored
        assert secret_digest.matches("tok-1", stored)
        assert not secret_digest.matches("tok-2", stored)

    def test_the_stored_digest_is_never_a_credential(self):
        stored = secret_digest.digest("tok-1")
        assert not secret_digest.matches(stored, stored)
        assert secret_digest.lookup_forms(stored) == [secret_digest.digest(stored)]

    def test_a_row_from_before_is_matched_as_it_is(self):
        assert secret_digest.matches("old-clear", "old-clear")
        assert secret_digest.lookup_forms("old-clear") == [
            secret_digest.digest("old-clear"),
            "old-clear",
        ]

    def test_nothing_matches_nothing(self):
        assert not secret_digest.matches("", "")
        assert not secret_digest.matches(None, secret_digest.digest(""))
        assert secret_digest.lookup_forms("") == []
        assert secret_digest.fingerprint(None) == ""

    def test_a_fingerprint_shows_no_part_of_the_value(self):
        token = "550e8400-e29b-41d4-a716-446655440000-a1b2c3d4e5f60718"
        label = secret_digest.fingerprint(token)
        assert len(label) == 12 and label not in token


class TestHostCredential:
    def test_issue_keeps_the_digest_and_hands_the_plaintext_once(self):
        host = models.Host(fqdn="h.example.com")
        token = host_credential.issue(host)
        assert host.host_token == secret_digest.digest(token)
        assert host_credential.deliverable(host) == token
        # A host loaded later has nothing to hand out.
        later = models.Host(fqdn="h.example.com", host_token=host.host_token)
        assert host_credential.deliverable(later) is None

    def test_a_clear_row_from_before_is_still_delivered(self):
        host = models.Host(fqdn="h.example.com", host_token="old-clear-token")
        assert host_credential.deliverable(host) == "old-clear-token"

    def test_the_claim_check_and_the_poll_accept_the_token_not_the_digest(self):
        host = models.Host(fqdn="h.example.com")
        token = host_credential.issue(host)
        assert agent_identity._token_matches(token, host.host_token)
        assert not agent_identity._token_matches(host.host_token, host.host_token)

    def test_the_poll_refuses_the_digest(self):
        from fastapi import HTTPException  # noqa: PLC0415

        from backend.api import agent_poll  # noqa: PLC0415

        host = models.Host(id=uuid.uuid4(), fqdn="h.example.com")
        token = host_credential.issue(host)

        class _Query:
            def filter(self, *_args):
                return self

            def first(self):
                return host

        db = SimpleNamespace(query=lambda *_a: _Query())
        with patch.object(agent_poll, "_refuse_unbound", lambda *_a: None):
            assert agent_poll._verify_host(db, str(host.id), token) is host
            with pytest.raises(HTTPException):
                agent_poll._verify_host(db, str(host.id), host.host_token)


class TestRegistrationReply:
    def test_the_token_goes_only_with_a_credential_minted_now(self):
        from backend.api.host_registration import (  # noqa: PLC0415
            registration_reply,
        )

        host = models.Host(id=uuid.uuid4(), fqdn="h.example.com")
        token = host_credential.issue(host)
        assert registration_reply(host, issue_credential=True)["host_token"] == token
        later = models.Host(id=host.id, fqdn=host.fqdn, host_token=host.host_token)
        assert registration_reply(later, issue_credential=True)["host_token"] is None
        assert "host_token" not in registration_reply(host, issue_credential=False)


# ---------------------------------------------------------------------------
# Notification channel settings, encrypted
# ---------------------------------------------------------------------------


class TestEncryptedJSON:
    CONFIG = {"url": "https://hooks.example.com/T0/B0/xyzzy", "headers": {"X": "1"}}

    def test_round_trip_and_no_clear_text(self):
        stored = at_rest.encrypt_json(self.CONFIG, SECURITY)
        assert set(stored) == {"enc1"} and "xyzzy" not in str(stored)
        assert at_rest.decrypt_json(stored, SECURITY) == self.CONFIG
        assert at_rest.encrypt_json(stored, SECURITY) == stored

    def test_old_clear_rows_still_read_and_a_lost_key_reads_empty(self):
        assert at_rest.decrypt_json(self.CONFIG, SECURITY) == self.CONFIG
        stored = at_rest.encrypt_json(self.CONFIG, SECURITY)
        assert at_rest.decrypt_json(stored, {"jwt_secret": "rotated"}) == {}

    def test_the_column_stores_it_encrypted(self):
        engine = sa.create_engine("sqlite://")
        try:
            models.NotificationChannel.__table__.create(engine)
            with patch.object(
                at_rest.config, "get_config", return_value={"security": SECURITY}
            ):
                with engine.begin() as conn:
                    conn.execute(
                        models.NotificationChannel.__table__.insert().values(
                            id=str(uuid.uuid4()),
                            name="hook",
                            channel_type="webhook",
                            config=self.CONFIG,
                            enabled=True,
                            created_at=sa.func.now(),
                            updated_at=sa.func.now(),
                        )
                    )
                with engine.connect() as conn:
                    raw = conn.execute(
                        sa.text("SELECT config FROM notification_channel")
                    ).scalar()
                    read = conn.execute(
                        sa.select(models.NotificationChannel.__table__.c.config)
                    ).scalar()
            assert "xyzzy" not in raw and "enc1" in raw
            assert read == self.CONFIG
        finally:
            engine.dispose()


# ---------------------------------------------------------------------------
# The q166 migration
# ---------------------------------------------------------------------------


@pytest.fixture
def q166_engine():
    """The tables q166 touches, in memory; disposed after the test."""
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            for ddl in (
                "CREATE TABLE host (id TEXT PRIMARY KEY, host_token VARCHAR(256))",
                "CREATE TABLE registration_keys (id TEXT PRIMARY KEY, key VARCHAR(128))",
                "CREATE TABLE host_child (id TEXT PRIMARY KEY, "
                "auto_approve_token VARCHAR(36))",
                "CREATE TABLE notification_channel (id TEXT PRIMARY KEY, config JSON)",
            ):
                conn.execute(sa.text(ddl))
            conn.execute(
                sa.text(
                    "INSERT INTO host VALUES ('h1', 'clear-host-token'), "
                    "('h2', NULL), ('h3', :done)"
                ),
                {"done": secret_digest.digest("already")},
            )
            conn.execute(sa.text("INSERT INTO registration_keys VALUES ('k1', 'rk')"))
            conn.execute(
                sa.text("INSERT INTO host_child VALUES ('c1', :t)"),
                {"t": "6f0e3a52-1111-4222-8333-944455556666"},
            )
            conn.execute(
                sa.text("INSERT INTO notification_channel VALUES ('n1', :c)"),
                {"c": '{"webhook_url": "https://hooks.example.com/SECRETPATH"}'},
            )
        yield engine
    finally:
        engine.dispose()


def _upgrade(migration, engine, security):
    with engine.begin() as conn, patch.object(
        migration, "_security_config", return_value=security
    ):
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()


def test_the_migration_digests_tokens_and_encrypts_channels(q166_engine):
    migration = _load(
        "q166secretsdigest",
        "alembic/versions/q166secretsdigest_credentials_as_digests.py",
    )
    for _ in range(2):  # idempotent
        _upgrade(migration, q166_engine, SECURITY)
    with q166_engine.connect() as conn:
        hosts = dict(conn.execute(sa.text("SELECT id, host_token FROM host")).all())
        key = conn.execute(sa.text("SELECT key FROM registration_keys")).scalar()
        child = conn.execute(
            sa.text("SELECT auto_approve_token FROM host_child")
        ).scalar()
        channel = conn.execute(
            sa.text("SELECT config FROM notification_channel")
        ).scalar()
    columns = {c["name"]: c for c in sa.inspect(q166_engine).get_columns("host_child")}
    assert hosts == {
        "h1": secret_digest.digest("clear-host-token"),
        "h2": None,
        "h3": secret_digest.digest("already"),
    }
    assert key == secret_digest.digest("rk")
    assert child == secret_digest.digest("6f0e3a52-1111-4222-8333-944455556666")
    assert columns["auto_approve_token"]["type"].length == 128
    assert "SECRETPATH" not in channel
    import json  # noqa: PLC0415

    assert at_rest.decrypt_json(json.loads(channel), SECURITY) == {
        "webhook_url": "https://hooks.example.com/SECRETPATH"
    }


def test_without_a_key_channels_stay_readable(q166_engine, capsys):
    migration = _load(
        "q166secretsdigest_b",
        "alembic/versions/q166secretsdigest_credentials_as_digests.py",
    )
    _upgrade(migration, q166_engine, {})
    with q166_engine.connect() as conn:
        channel = conn.execute(
            sa.text("SELECT config FROM notification_channel")
        ).scalar()
        host = conn.execute(
            sa.text("SELECT host_token FROM host WHERE id='h1'")
        ).scalar()
    assert "SECRETPATH" in channel  # untouched, encrypted on its next write
    assert host == secret_digest.digest("clear-host-token")  # digests need no key
    assert "next write" in capsys.readouterr().out


def test_the_migration_is_the_only_head():
    migration = _load(
        "q166secretsdigest_c",
        "alembic/versions/q166secretsdigest_credentials_as_digests.py",
    )
    assert migration.revision == "q166secretsdigest"
    assert migration.down_revision


# ---------------------------------------------------------------------------
# Every log record redacted when it is made
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "line, secret",
    [
        ("login password=hunter2 for x", "hunter2"),
        ('{"client_secret": "abc123def"}', "abc123def"),
        ("Authorization: Bearer eyJhbGciOi.payload.sig", "eyJhbGciOi"),
        # Joined at run time too: a whole Vault-token literal trips GitHub's
        # secret scanning (a made-up value, 2026-12-21).
        (
            "token " + "s." + "8T8YVt6beL48" + "l1u8alWiCan2" + " renewed",
            "s." + "8T8YVt6beL48",
        ),
        ("db postgresql://sysmanage:pa55word@db:5432/x", "pa55word"),
        # Joined at run time: a whole JWT literal trips secret scanners.
        (
            "jwt " + ".".join(("eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiJhZG1pbiJ9", "c2ln")),
            "eyJzdWIiOiJhZG1pbiJ9",
        ),
        ("-----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY-----", "MIIabc"),
        ("smtp_password: 'p@ss w0rd'", "p@ss w0rd"),
        ("vault_token=hvs.CAESIabcdefghijklmnopqrstu", "CAESIabcdefghijklmnop"),
    ],
)
def test_secret_shapes_are_cut_out(line, secret):
    assert secret not in log_redaction.redact_text(line)


@pytest.mark.parametrize(
    "line",
    [
        "host_token_sha256=3f9a2b1c4d5e queued",
        "secret_id=1234 secret_type=ssh_key",
        "Deployed 3 packages to services.example.com",
        "token_count=4 api_key_set=True",
    ],
)
def test_harmless_lines_are_kept(line):
    assert log_redaction.redact_text(line) == line


@pytest.mark.parametrize(
    "line, redacted",
    [
        ('"password": "x"', '"password": "[REDACTED]"'),
        ("'token'='x' y", "'token'='[REDACTED]' y"),
        ('\\"secret\\": \\"x\\"', '\\"secret\\": [REDACTED]'),
        ("mypassword=x", "mypassword=[REDACTED]"),
        # a key is a whole word, never the end of one
        ("a.password=x", "a.password=[REDACTED]"),
        ("'a'password=x", "'a'password=[REDACTED]"),
        ("password='x'token=y", "password='[REDACTED]'token=[REDACTED]"),
        ("name=x password = y", "name=x password = [REDACTED]"),
    ],
)
def test_pair_keys_are_whole_words_quoted_or_not(line, redacted):
    assert log_redaction.redact_text(line) == redacted


@pytest.mark.parametrize(
    "hostile",
    ["a" * 200_000, '"a' * 100_000, "a:" * 100_000, "'x" * 100_000 + ":"],
)
def test_pair_matching_is_linear(hostile):
    started = time.monotonic()
    log_redaction.redact_text(hostile)
    assert time.monotonic() - started < 2


def test_installed_redaction_covers_messages_and_tracebacks(caplog):
    log_redaction.install()
    assert log_redaction.installed()
    log_redaction.install()  # once
    log = logging.getLogger("sysmanage.test.redaction")
    with caplog.at_level(logging.INFO, logger=log.name):
        # nosemgrep: python-logger-credential-disclosure -- test: a fake password must be redacted
        log.info("connecting with password=%s", "hunter2")
        try:
            raise RuntimeError("bad client_secret=abc123def")
        except RuntimeError:
            log.exception("failed")
    text = caplog.text
    assert "hunter2" not in text and "abc123def" not in text
    assert "[REDACTED]" in text


def test_the_server_installs_it_when_logging_is_configured():
    from backend.startup import logging_config  # noqa: PLC0415

    with patch.object(log_redaction, "install") as install:
        logging_config.configure_logging()
    install.assert_called_once()


# ---------------------------------------------------------------------------
# The regression gate: no log call shows a secret-named value
# ---------------------------------------------------------------------------

checker = _load("check_secret_logging", "scripts/check_secret_logging.py")


@pytest.mark.parametrize(
    "source",
    [
        "logger.info('token %s', token)",
        "logger.warning('x %s', user.password)",
        "log.error(f'secret {cfg[\"client_secret\"]}')",
        "self.logger.debug('k=%s' % (api_key,))",
        "logging.info('pw %s', str(smtp_password))",
        "logger.info('v %s', settings.get('vault_token'))",
    ],
)
def test_the_checker_finds_a_secret_in_a_log_call(source):
    assert checker.scan_source(source)


@pytest.mark.parametrize(
    "source",
    [
        "logger.info('token %s', fingerprint(token))",
        "logger.info('has token %s', bool(token))",
        "logger.info('name %s', secret.name)",
        "logger.info('platform %s', platform_token)",
        "logger.info('x %s', token)  # secret-log-ok: a test token",
        "print(token)",
    ],
)
def test_the_checker_leaves_safe_calls_alone(source):
    assert not checker.scan_source(source)


def test_cython_sources_are_read_as_python():
    source = (
        'include "x.pxi"\n'
        "cpdef dict f(str token, int n=0):\n"
        "    cdef str name\n"
        "    logger.info('t %s', token)\n"
    )
    found = checker.scan_source(checker.python_from_cython(source))
    assert [line for _path, line, _names in found] == [4]


def test_no_log_call_in_the_server_shows_a_secret(capsys):
    """The gate: backend/ and scripts/ are clean."""
    assert (
        checker.main([str(ROOT / "backend"), str(ROOT / "scripts")]) == 0
    ), capsys.readouterr().out
