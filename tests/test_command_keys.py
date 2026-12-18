# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's command-signing keys and where messages get signed (28.4)."""

# pylint: disable=redefined-outer-name,protected-access

import json
import os
import sys
import time
import uuid
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.persistence import models
from backend.persistence.db import Base
from backend.security import command_keys, pq_channel, signed_command
from backend.websocket.messages import create_command_message
from backend.websocket.queue_enums import QueueDirection
from backend.websocket.queue_operations import QueueOperations

if not pq_channel.supported():
    pytest.skip("no ML-KEM / ML-DSA here", allow_module_level=True)

IDENTITY = pq_channel.modules()[1].MLDSA87PrivateKey.generate()
PIN = pq_channel.key_sha256(IDENTITY.public_key().public_bytes_raw())


@pytest.fixture(autouse=True)
def key_dir(tmp_path):
    with patch.object(
        command_keys, "key_path", lambda: tmp_path / command_keys.KEY_FILE
    ):
        command_keys._cache.update({"mtime": None, "pairs": []})
        yield tmp_path
    command_keys._cache.update({"mtime": None, "pairs": []})


def _agent_keys(now=None):
    document = command_keys.announcement(IDENTITY, now)
    return {
        key.kid: key for key in signed_command.verify_announcement(document, PIN)[1]
    }


def test_the_first_signature_creates_the_keys_privately(key_dir):
    envelope = command_keys.sign_envelope(create_command_message("reboot_system"), "H1")
    path = key_dir / command_keys.KEY_FILE
    assert path.exists()
    if sys.platform != "win32":
        assert os.stat(path).st_mode & 0o777 == 0o600
    meta = signed_command.verify(envelope, _agent_keys(), "h1", int(time.time()))
    assert meta["host_id"] == "h1"


def test_the_window_covers_a_held_maintenance_window():
    with patch.object(command_keys, "_held_hours", return_value=168):
        envelope = command_keys.sign_envelope(create_command_message("x"), "h")
    meta = envelope["signature"]
    assert meta["expires_at"] - meta["issued_at"] == 168 * 3600 + 3600


def test_a_scheduled_message_is_valid_from_its_start():
    later = int(time.time()) + 7200
    with patch.object(command_keys, "_held_hours", return_value=1):
        envelope = command_keys.sign_envelope(create_command_message("x"), "h", later)
    assert envelope["signature"]["expires_at"] == later + 7200


def test_non_json_values_are_signed_as_they_travel():
    message = create_command_message("x", {"when": uuid.UUID(int=5)})
    envelope = command_keys.sign_envelope(message, "h")
    wire = json.loads(json.dumps(envelope))
    assert signed_command.verify(wire, _agent_keys(), "h", int(time.time()))


def test_rotation_announces_ahead_and_keeps_signing_with_the_old_key():
    now = int(time.time())
    old = command_keys.sign_envelope(create_command_message("x"), "h")
    new = command_keys.rotate(now)
    assert new.active_from == now + signed_command.ANNOUNCE_AHEAD_SECONDS
    keys = _agent_keys(now)
    assert new.public.kid in keys and old["signature"]["kid"] in keys
    again = command_keys.sign_envelope(create_command_message("y"), "h")
    assert again["signature"]["kid"] == old["signature"]["kid"]
    later = command_keys._signing_pair(new.active_from + 1)
    assert later.public.kid == new.public.kid


def test_replace_withdraws_the_old_key_at_once():
    old = command_keys.sign_envelope(create_command_message("x"), "h")
    new = command_keys.replace()
    keys = _agent_keys()
    assert old["signature"]["kid"] not in keys and new.public.kid in keys
    with pytest.raises(signed_command.Refused) as caught:
        signed_command.verify(old, keys, "h", int(time.time()))
    assert caught.value.code == "unknown_key"


def test_without_ml_dsa_messages_go_unsigned():
    with patch.object(command_keys, "supported", return_value=False):
        envelope = command_keys.sign_envelope(create_command_message("x"), "h")
        assert "signature" not in envelope
        assert command_keys.announcement(IDENTITY) is None


def test_the_command_line(capsys):
    assert command_keys.main(["--rotate"]) == 0
    assert "command-signing key" in capsys.readouterr().out
    assert command_keys.main(["--replace"]) == 0


@pytest.fixture
def queue_db():
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    host_id = uuid.uuid4()
    session.add(models.Host(id=host_id, fqdn="a.example", active=True))
    session.commit()
    yield session, str(host_id)
    session.close()
    engine.dispose()


def _queued(session):
    return json.loads(session.query(models.MessageQueue).one().message_data)


def test_messages_queued_for_a_host_are_signed_for_it(queue_db):
    session, host_id = queue_db
    with patch("backend.services.agent_capability_service.assert_host_supports"):
        QueueOperations().enqueue_message(
            "command",
            create_command_message("reboot_system"),
            QueueDirection.OUTBOUND,
            host_id=host_id,
            db=session,
        )
    stored = _queued(session)
    meta = signed_command.verify(stored, _agent_keys(), host_id, int(time.time()))
    assert meta["host_id"] == host_id.lower()


def test_inbound_messages_are_not_signed(queue_db):
    session, host_id = queue_db
    QueueOperations().enqueue_message(
        "heartbeat",
        {"message_type": "heartbeat", "data": {}},
        QueueDirection.INBOUND,
        host_id=host_id,
        db=session,
        host_verified=True,
    )
    assert "signature" not in _queued(session)


def test_registration_success_is_signed_over_the_identity_it_names():
    """28.2: an agent holding command keys accepts a CHANGED identity only
    from a registration_success whose signed data names it."""
    from types import SimpleNamespace  # noqa: PLC0415
    from unittest.mock import MagicMock  # noqa: PLC0415

    from backend.api import message_handlers_core  # noqa: PLC0415

    host = SimpleNamespace(id=uuid.uuid4(), host_token="t" * 40, fqdn="web")
    with patch.object(message_handlers_core.AuditService, "log"), patch.object(
        message_handlers_core.report_window, "suggest", return_value=0
    ), patch("backend.services.logging_config_service.push_logging_to_host"):
        reply = message_handlers_core._process_approved_system_info(
            MagicMock(), host, "web", {}, "Linux", None, None, False
        )
    assert reply["message_type"] == "registration_success"
    assert reply["host_id"] == str(host.id)
    assert reply["data"] == {"host_id": str(host.id), "host_token": "t" * 40}
    meta = signed_command.verify(reply, _agent_keys(), str(host.id), int(time.time()))
    assert meta["host_id"] == str(host.id)
