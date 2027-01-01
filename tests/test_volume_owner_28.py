# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""A Mac's volume owner password (2026-12-20): kept in OpenBAO, encrypted
to the host in the signed command, never in the database, a queue row, a log
or an answer of the API."""

# pylint: disable=redefined-outer-name,protected-access

import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.persistence import models
from backend.persistence.db import Base
from backend.security import volume_owner_crypto as crypto
from backend.services import release_upgrade_service as release
from backend.services import volume_owner_credentials as credentials
from backend.services import volume_owner_dispatch as dispatch
from backend.websocket.messages import create_command_message
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

PASSWORD = "c0rrect-H0rse-volume-owner"  # nosec B105  # a test value
USER = "admin"


def _cert(key, days=30):
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "mac.example")])
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=2))
        .not_valid_after(now + timedelta(days=days))
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


HOST_KEY = ec.generate_private_key(ec.SECP384R1())


class FakeVault:
    """OpenBAO, in memory: what the server stored, by path."""

    def __init__(self):
        self.entries = {}
        self.deleted = []

    def store_secret(self, secret_name, secret_data, secret_type, secret_subtype=None):
        path = f"secret/data/secrets/{secret_type}/{secret_subtype}/{uuid.uuid4()}"
        self.entries[path] = {"name": secret_name, "content": secret_data}
        return {"vault_path": path, "vault_token": "ref-x", "version": 1}

    def retrieve_secret(self, vault_path, vault_token=None):
        return dict(self.entries[vault_path])

    def delete_secret(self, vault_path, vault_token=None):
        self.deleted.append(vault_path)
        self.entries.pop(vault_path, None)
        return True


@pytest.fixture
def vault():
    fake = FakeVault()
    with patch.object(credentials, "_vault", lambda vault=None: vault or fake):
        yield fake


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


def _mac(db, cert=True, key=HOST_KEY):
    host = models.Host(
        id=uuid.uuid4(),
        fqdn="macbook.example",
        active=True,
        platform="macOS",
        machine_architecture="arm64",
        client_certificate=_cert(key) if cert else None,
        certificate_serial="1234",
    )
    db.add(host)
    db.commit()
    return host


# --- encryption to the host ---------------------------------------------------


def test_the_envelope_opens_only_with_the_hosts_key():
    host = SimpleNamespace(client_certificate=_cert(HOST_KEY), certificate_serial="9")
    envelope = crypto.encrypt_for_host(host, USER, PASSWORD)
    assert PASSWORD not in json.dumps(envelope)
    assert crypto.decrypt_with_key(HOST_KEY, envelope) == (
        USER.encode() + b"\x00" + PASSWORD.encode()
    )
    other = ec.generate_private_key(ec.SECP384R1())
    with pytest.raises(Exception):
        crypto.decrypt_with_key(other, envelope)


@pytest.mark.parametrize(
    "pem, code",
    [
        (None, "no_host_certificate"),
        ("not a certificate", "no_host_certificate"),
        (
            _cert(rsa.generate_private_key(public_exponent=65537, key_size=3072)),
            "host_certificate_not_agent_key",
        ),
        (_cert(HOST_KEY, days=-1), "host_certificate_expired"),
    ],
    ids=["none", "garbage", "rsa", "expired"],
)
def test_no_usable_host_key_is_refused(pem, code):
    with pytest.raises(crypto.NoHostKey) as refused:
        crypto.host_public_key(SimpleNamespace(client_certificate=pem))
    assert refused.value.code == code


# --- OpenBAO store / read / clear ---------------------------------------------


def test_store_read_clear_keep_the_password_in_openbao_only(db, vault):
    host = _mac(db)
    stored = credentials.store(db, host, USER, PASSWORD, "op@example.com")
    db.commit()
    row = credentials.row_for(db, host.id)
    assert row.vault_path.startswith("secret/data/secrets/volume_owner/server/")
    assert vault.entries[row.vault_path]["content"] == PASSWORD
    assert stored["replaced"] is None
    # Nothing of the password in the database row.
    assert PASSWORD not in json.dumps(
        {c.name: str(getattr(row, c.name)) for c in row.__table__.columns}
    )
    assert credentials.read(row) == (USER, PASSWORD)

    first_path = row.vault_path
    again = credentials.store(db, host, "owner2", "n3w-pass", "op@example.com")
    db.commit()
    assert again["replaced"] == first_path
    assert credentials.row_for(db, host.id).vault_path != first_path
    path = credentials.clear(db, host.id)
    db.commit()
    assert credentials.delete_entry(path)
    assert path in vault.deleted
    assert credentials.row_for(db, host.id) is None


def test_store_uses_the_tenants_own_path(db, vault):
    host = _mac(db)
    tenant = str(uuid.uuid4())
    with patch(
        "backend.persistence.tenant_context.get_active_tenant", return_value=tenant
    ):
        credentials.store(db, host, USER, PASSWORD, "op@example.com")
    assert f"/volume_owner/{tenant}/" in credentials.row_for(db, host.id).vault_path


def test_another_tenants_reference_is_refused(db, vault):
    host = _mac(db)
    db.add(
        models.HostVolumeOwner(
            host_id=host.id,
            username=USER,
            vault_path=f"secret/data/secrets/volume_owner/{uuid.uuid4()}/x",
            set_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )
    db.commit()
    with patch(
        "backend.persistence.tenant_context.get_active_tenant",
        return_value=str(uuid.uuid4()),
    ):
        with pytest.raises(credentials.CredentialUnavailable) as refused:
            credentials.read(credentials.row_for(db, host.id))
    assert refused.value.code == "foreign_tenant"


@pytest.mark.parametrize(
    "username, password",
    [
        ("", PASSWORD),
        ("-rf", PASSWORD),
        ("ad min", PASSWORD),
        ("ad\nmin", PASSWORD),
        (USER, ""),
        (USER, "two\nlines"),
        (USER, "x" * 1025),
    ],
    ids=["empty", "option", "space", "newline", "no-password", "two-lines", "long"],
)
def test_bad_input_is_refused_before_openbao(db, vault, username, password):
    host = _mac(db)
    with pytest.raises(credentials.CredentialRefused) as refused:
        credentials.store(db, host, username, password, "op")
    assert refused.value.status == 422
    assert password not in str(refused.value) or not password
    assert not vault.entries


def test_describe_never_holds_the_password_or_its_path(db, vault):
    host = _mac(db)
    credentials.store(db, host, USER, PASSWORD, "op@example.com")
    answer = credentials.status(db, host.id)
    assert answer["set"] and answer["username"] == USER
    assert answer["set_by"] == "op@example.com"
    text = json.dumps(answer)
    assert PASSWORD not in text and "secret/" not in text
    assert credentials.status(db, uuid.uuid4()) == {"set": False}


# --- dispatch: encrypted into the signed command, never in the queue row ------


def _queued(db):
    return json.loads(db.query(models.MessageQueue).one().message_data)


def _enqueue(db, host, message):
    with patch(
        "backend.services.agent_capability_service.assert_host_supports"
    ), patch.object(dispatch, "_audit") as audit:
        QueueOperations().enqueue_message(
            "command", message, QueueDirection.OUTBOUND, host_id=str(host.id), db=db
        )
    db.commit()
    return audit


MAC_UPDATE = {"package_name": "macOS 15.8.5", "package_manager": "mac_app_store"}


def test_a_macos_update_carries_the_password_encrypted_to_the_host(db, vault):
    host = _mac(db)
    credentials.store(db, host, USER, PASSWORD, "op")
    db.commit()
    message = create_command_message("apply_updates", {"packages": [MAC_UPDATE]})
    audit = _enqueue(db, host, message)
    raw = db.query(models.MessageQueue).one().message_data
    assert PASSWORD not in raw
    envelope = json.loads(raw)["data"]["parameters"][dispatch.PARAMETER]
    assert crypto.decrypt_with_key(HOST_KEY, envelope).endswith(PASSWORD.encode())
    # The caller's message is left alone.
    assert dispatch.PARAMETER not in message["data"]["parameters"]
    assert credentials.row_for(db, host.id).last_sent_at is not None
    args, _kwargs = audit.call_args
    assert args[-1] == "sent" and PASSWORD not in repr(audit.call_args)


def test_the_signature_covers_the_encrypted_password(db, vault):
    from backend.security import command_keys, pq_channel  # noqa: PLC0415

    if not pq_channel.supported():
        pytest.skip("no ML-DSA here")
    host = _mac(db)
    credentials.store(db, host, USER, PASSWORD, "op")
    db.commit()
    message = create_command_message(
        "os_release_upgrade", {"method": "macos-startosinstall", "to_version": "26.1"}
    )
    with patch.object(
        command_keys, "sign_envelope", wraps=command_keys.sign_envelope
    ) as sign:
        _enqueue(db, host, message)
    signed_over = sign.call_args[0][0]
    assert "ciphertext" in signed_over["data"]["parameters"][dispatch.PARAMETER]


def test_without_a_host_key_the_command_says_why_and_holds_no_password(db, vault):
    host = _mac(db, cert=False)
    credentials.store(db, host, USER, PASSWORD, "op")
    db.commit()
    audit = _enqueue(
        db, host, create_command_message("apply_updates", {"packages": [MAC_UPDATE]})
    )
    raw = db.query(models.MessageQueue).one().message_data
    assert PASSWORD not in raw
    assert json.loads(raw)["data"]["parameters"][dispatch.PARAMETER] == {
        "unavailable": "no_host_certificate"
    }
    assert audit.call_args[0][-1] == "no_host_certificate"


@pytest.mark.parametrize(
    "message",
    [
        create_command_message(
            "apply_updates",
            {"packages": [{"package_name": "vim", "package_manager": "homebrew"}]},
        ),
        create_command_message("os_release_upgrade", {"method": "do-release-upgrade"}),
        create_command_message("reboot_system"),
    ],
)
def test_other_commands_never_carry_it(db, vault, message):
    host = _mac(db)
    credentials.store(db, host, USER, PASSWORD, "op")
    db.commit()
    audit = _enqueue(db, host, message)
    assert dispatch.PARAMETER not in json.dumps(_queued(db)["data"]["parameters"])
    audit.assert_not_called()


def test_a_host_without_a_credential_gets_nothing(db, vault):
    host = _mac(db)
    audit = _enqueue(
        db, host, create_command_message("apply_updates", {"packages": [MAC_UPDATE]})
    )
    assert dispatch.PARAMETER not in _queued(db)["data"]["parameters"]
    audit.assert_not_called()


def test_update_system_carries_the_password_encrypted_to_the_host(db, vault):
    """update_system names no packages (the agent picks them from its own
    scan, which on a Mac can hold a macOS point release), so a Mac with a
    password set gets it, encrypted, under the signature."""
    host = _mac(db)
    credentials.store(db, host, USER, PASSWORD, "op")
    db.commit()
    audit = _enqueue(db, host, create_command_message("update_system"))
    raw = db.query(models.MessageQueue).one().message_data
    assert PASSWORD not in raw
    envelope = json.loads(raw)["data"]["parameters"][dispatch.PARAMETER]
    assert crypto.decrypt_with_key(HOST_KEY, envelope).endswith(PASSWORD.encode())
    assert audit.call_args[0][2] == "update_system"
    assert audit.call_args[0][-1] == "sent"


def test_update_system_without_a_host_key_holds_no_password(db, vault):
    host = _mac(db, cert=False)
    credentials.store(db, host, USER, PASSWORD, "op")
    db.commit()
    _enqueue(db, host, create_command_message("update_system"))
    raw = db.query(models.MessageQueue).one().message_data
    assert PASSWORD not in raw
    assert json.loads(raw)["data"]["parameters"][dispatch.PARAMETER] == {
        "unavailable": "no_host_certificate"
    }


def test_update_system_to_a_host_without_a_password_is_unchanged(db, vault):
    host = _mac(db)
    audit = _enqueue(db, host, create_command_message("update_system"))
    assert _queued(db)["data"]["parameters"] == {}
    audit.assert_not_called()


def test_update_system_needs_the_credential():
    assert dispatch.needs_credential(create_command_message("update_system"))


def test_each_use_is_audited_without_the_secret(db):
    with patch("backend.services.audit_service.AuditService.log") as log, patch(
        "backend.persistence.db.get_engine", return_value=db.get_bind()
    ):
        dispatch._audit("h1", "mac.example", "apply_updates", USER, "sent")
    kwargs = log.call_args.kwargs
    assert kwargs["details"]["volume_owner_account"] == USER
    assert PASSWORD not in repr(log.call_args)


# --- release-upgrade eligibility ----------------------------------------------


def _answer(**extra):
    answer = {
        "method": "macos-startosinstall",
        "supported": False,
        "eligible": False,
        "reason": "needs_volume_owner",
        "accepts_volume_owner": True,
        "targets": ["26.1"],
    }
    answer.update(extra)
    return answer


def test_a_set_password_makes_the_mac_upgradeable(db, vault):
    host = _mac(db)
    answer = _answer()
    credentials.apply_to_eligibility(db, host, answer)
    assert not answer["eligible"] and answer["volume_owner"] == {"set": False}
    credentials.store(db, host, USER, PASSWORD, "op")
    answer = _answer()
    credentials.apply_to_eligibility(db, host, answer)
    assert answer["eligible"] and answer["reason"] is None
    assert PASSWORD not in json.dumps(answer, default=str)


def test_eligibility_names_what_is_still_missing(db, vault):
    host = _mac(db, cert=False)
    credentials.store(db, host, USER, PASSWORD, "op")
    answer = _answer()
    credentials.apply_to_eligibility(db, host, answer)
    assert answer["reason"] == "no_host_certificate" and not answer["eligible"]
    answer = _answer(accepts_volume_owner=False)
    credentials.apply_to_eligibility(db, host, answer)
    assert answer["reason"] == "agent_outdated"
    other = _answer(reason="not_privileged")
    credentials.apply_to_eligibility(db, host, other)
    assert other["reason"] == "not_privileged" and "volume_owner" not in other


def test_host_rows_apply_it(db, vault):
    host = _mac(db)
    credentials.store(db, host, USER, PASSWORD, "op")
    db.commit()
    with patch.object(release, "eligibility", return_value=_answer()):
        rows = release.host_rows(db, [host])
    assert rows[0]["eligible"] and rows[0]["volume_owner"]["set"]


def test_applies_to_apple_silicon_macs_only():
    mac = SimpleNamespace(platform="macOS", machine_architecture="arm64",
                          platform_release="15.8", os_details=None,
                          agent_capabilities=None)  # fmt: skip
    intel = SimpleNamespace(**{**vars(mac), "machine_architecture": "x86_64"})
    linux = SimpleNamespace(**{**vars(mac), "platform": "Linux"})
    assert credentials.applies_to(mac)
    assert not credentials.applies_to(intel)
    assert not credentials.applies_to(linux)


# --- deleting the host deletes the secret -------------------------------------


def test_deleting_the_host_deletes_its_password(db, vault):
    from backend.services import host_removal  # noqa: PLC0415

    host = _mac(db)
    credentials.store(db, host, USER, PASSWORD, "op")
    db.commit()
    path = credentials.row_for(db, host.id).vault_path
    with patch.object(host_removal._backup_gone, "retain_host"), patch.object(
        host_removal, "sessionmaker"
    ), patch("backend.services.host_tenant_index.unbind_host"):
        host_removal.remove_host(db, host, "op", None)
    assert path in vault.deleted and path not in vault.entries
    assert db.query(models.HostVolumeOwner).count() == 0
