# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""No secret in the database in clear (ROADMAP 28.5): credentials the server
sends are encrypted at rest, secrets rows hold a reference instead of the
server's OpenBAO token, the q157 migration converts existing rows, and the
Ubuntu Pro key never goes back to a client."""

# pylint: disable=redefined-outer-name

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import sqlalchemy as sa

from backend.persistence import models
from backend.security import at_rest

ROOT = Path(__file__).resolve().parents[1]
SECURITY = {"jwt_secret": "a-test-jwt-secret-for-at-rest"}
PRO_KEY = "C1234567890abcdefghijklmnop"


def _load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestAtRest:
    def test_round_trip_and_prefix(self):
        stored = at_rest.encrypt("hunter2", SECURITY)
        assert stored.startswith(at_rest.PREFIX) and "hunter2" not in stored
        assert at_rest.decrypt(stored, SECURITY) == "hunter2"
        # Encrypting twice never double-wraps
        assert at_rest.encrypt(stored, SECURITY) == stored

    def test_legacy_clear_values_still_read(self):
        assert at_rest.decrypt("clear-old-row", SECURITY) == "clear-old-row"
        assert at_rest.encrypt(None, SECURITY) is None

    def test_another_key_reads_as_unset(self, caplog):
        stored = at_rest.encrypt("hunter2", SECURITY)
        assert at_rest.decrypt(stored, {"jwt_secret": "rotated"}) is None
        assert "hunter2" not in caplog.text

    def test_the_key_is_not_the_mfa_key(self):
        from backend.security import (
            mfa_crypto,
        )  # pylint: disable=import-outside-toplevel

        with patch.object(
            mfa_crypto.config, "get_config", return_value={"security": SECURITY}
        ):
            mfa = mfa_crypto.encrypt_totp_secret("x")
        stored = at_rest.encrypt("x", SECURITY)
        assert at_rest.decrypt(at_rest.PREFIX + mfa, SECURITY) is None
        assert stored != at_rest.PREFIX + mfa


def test_the_ubuntu_pro_key_is_stored_encrypted(db_session):
    from datetime import datetime  # pylint: disable=import-outside-toplevel

    now = datetime(2026, 12, 18)
    db_session.add(
        models.UbuntuProSettings(master_key=PRO_KEY, created_at=now, updated_at=now)
    )
    db_session.commit()
    raw = db_session.execute(
        sa.text("SELECT master_key FROM ubuntu_pro_settings")
    ).scalar()
    assert raw.startswith(at_rest.PREFIX) and PRO_KEY not in raw
    db_session.expire_all()
    assert db_session.query(models.UbuntuProSettings).one().master_key == PRO_KEY


def test_the_ubuntu_pro_key_never_goes_back_to_the_client():
    from backend.api import (
        ubuntu_pro_settings,
    )  # pylint: disable=import-outside-toplevel

    row = MagicMock(
        id="0b7d3e3c-0000-4000-8000-000000000001",
        master_key=PRO_KEY,
        organization_name="Acme",
        auto_attach_enabled=True,
    )
    row.created_at = row.updated_at = __import__("datetime").datetime(2026, 12, 18)
    public = ubuntu_pro_settings._public(row)  # pylint: disable=protected-access
    assert public.master_key is None and public.has_master_key is True
    assert PRO_KEY not in public.model_dump_json()


def test_an_overlong_ubuntu_pro_key_is_refused():
    import pytest  # pylint: disable=import-outside-toplevel
    from pydantic import ValidationError  # pylint: disable=import-outside-toplevel

    from backend.api.ubuntu_pro_settings import (  # pylint: disable=import-outside-toplevel
        UbuntuProSettingsUpdate,
    )

    with pytest.raises(ValidationError):
        UbuntuProSettingsUpdate(master_key="C" + "x" * 200)


@pytest.fixture
def migration_engine():
    """The tables the migration touches, in memory; disposed after the test
    (an undisposed engine's connection is closed by the garbage collector
    inside some later test, which then fails on the ResourceWarning)."""
    engine = sa.create_engine("sqlite://")
    try:
        _fill(engine)
        yield engine
    finally:
        engine.dispose()


def _fill(engine):
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE secrets (id TEXT PRIMARY KEY, name TEXT, "
                "secret_type TEXT, vault_token TEXT, created_at TEXT)"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TABLE graylog_integration_settings "
                "(id TEXT PRIMARY KEY, api_token_vault_token TEXT)"
            )
        )
        conn.execute(
            sa.text(
                "CREATE TABLE ubuntu_pro_settings (id TEXT PRIMARY KEY, master_key TEXT)"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO secrets VALUES "
                "('a', 'Graylog API Token', 'API Token', 'hvs.ROOTTOKEN', '2026-01-01'),"
                "('b', 'ssh', 'ssh_key', 'hvs.ROOTTOKEN', '2026-01-02'),"
                "('c', 'kept', 'ssh_key', 'ref-already', '2026-01-03')"
            )
        )
        conn.execute(
            sa.text(
                "INSERT INTO graylog_integration_settings VALUES ('g', 'hvs.ROOTTOKEN')"
            )
        )
        conn.execute(
            sa.text("INSERT INTO ubuntu_pro_settings VALUES ('u', :key)"),
            {"key": PRO_KEY},
        )


def test_the_migration_converts_existing_rows(
    migration_engine,
):
    migration = _load(
        "q157secretsatrest", "alembic/versions/q157secretsatrest_secrets_at_rest.py"
    )
    engine = migration_engine
    for _ in range(2):  # idempotent
        with engine.begin() as conn, patch.object(
            migration, "_security_config", return_value=SECURITY
        ):
            migration._repoint_integrations(  # pylint: disable=protected-access
                conn,
                migration._reference_secrets(conn),  # pylint: disable=protected-access
            )
            migration._encrypt_columns(conn)  # pylint: disable=protected-access
    with engine.connect() as conn:
        tokens = dict(
            conn.execute(sa.text("SELECT id, vault_token FROM secrets")).all()
        )
        graylog = conn.execute(
            sa.text("SELECT api_token_vault_token FROM graylog_integration_settings")
        ).scalar()
        key = conn.execute(
            sa.text("SELECT master_key FROM ubuntu_pro_settings")
        ).scalar()
    assert all(value.startswith("ref-") for value in tokens.values())
    assert "ROOTTOKEN" not in "".join(tokens.values())
    assert tokens["c"] == "ref-already"
    assert len(set(tokens.values())) == 3
    assert graylog == tokens["a"]
    assert at_rest.decrypt(key, SECURITY) == PRO_KEY and PRO_KEY not in key


def test_without_a_key_the_migration_leaves_credentials_readable(
    capsys, migration_engine
):
    migration = _load(
        "q157secretsatrest_b", "alembic/versions/q157secretsatrest_secrets_at_rest.py"
    )
    engine = migration_engine
    with engine.begin() as conn, patch.object(
        migration, "_security_config", return_value={}
    ):
        migration._encrypt_columns(conn)  # pylint: disable=protected-access
    with engine.connect() as conn:
        assert (
            conn.execute(sa.text("SELECT master_key FROM ubuntu_pro_settings")).scalar()
            == PRO_KEY
        )
    assert "next write" in capsys.readouterr().out
