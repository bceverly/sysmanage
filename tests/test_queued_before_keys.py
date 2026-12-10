# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Messages waiting in the queue when the command keys are first made are
signed once (security/queued_before_keys.py); nothing else is, ever."""

import json
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.persistence.db import Base
from backend.persistence.models import MessageQueue
from backend.security import command_keys, queued_before_keys

HOST = uuid.uuid4()


@pytest.fixture(name="make")
def _make(tmp_path):
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    with patch.object(
        command_keys, "key_path", lambda: tmp_path / command_keys.KEY_FILE
    ):
        command_keys._cache.update({"mtime": None, "pairs": []})
        yield sessionmaker(bind=engine)
    command_keys._cache.update({"mtime": None, "pairs": []})
    engine.dispose()


def _row(
    session, name, *, direction="outbound", status="pending", host=HOST, data=None
):
    session.add(
        MessageQueue(
            id=uuid.uuid4(), host_id=host, message_id=str(uuid.uuid4()),
            direction=direction, message_type="command",
            message_data=json.dumps(data or {"message_type": "command", "n": name}),
            status=status, priority="normal",
            created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        )
    )  # fmt: skip


def _signed(session):
    return {
        json.loads(r.message_data).get("n"): "signature" in json.loads(r.message_data)
        for r in session.query(MessageQueue).all()
    }


def test_waiting_outbound_messages_are_signed_and_nothing_else(make):
    session = make()
    _row(session, "pending")
    _row(session, "sent", status="sent")
    _row(session, "done", status="completed")
    _row(session, "failed", status="failed")
    _row(session, "inbound", direction="inbound")
    _row(session, "no-host", host=None)
    session.commit()

    signed = queued_before_keys.sign_waiting_messages([("bootstrap", None, make())])

    assert signed == 2
    assert _signed(make()) == {
        "pending": True, "sent": True, "done": False, "failed": False,
        "inbound": False, "no-host": False,
    }  # fmt: skip


def test_an_already_signed_message_is_left_alone(make):
    session = make()
    _row(session, "x", data={"n": "x", "signature": {"kept": True}})
    session.commit()
    assert queued_before_keys.sign_waiting_messages([("b", None, make())]) == 0
    row = make().query(MessageQueue).one()
    assert json.loads(row.message_data)["signature"] == {"kept": True}


def test_one_broken_database_does_not_stop_the_others(make):
    good = make()
    _row(good, "pending")
    good.commit()

    class Broken:
        def query(self, *_):
            raise RuntimeError("tenant database down")

        def rollback(self):
            pass

        def close(self):
            pass

    databases = [("tenant t1", "t1", Broken()), ("bootstrap", None, make())]
    assert queued_before_keys.sign_waiting_messages(databases) == 1


def test_only_the_very_first_keys_start_the_sweep(make):
    with patch.object(queued_before_keys, "start") as start:
        command_keys.sign_envelope({"message_type": "command"}, HOST)
        command_keys.sign_envelope({"message_type": "command"}, HOST)
        assert start.call_count == 1  # the first keys, not every signature
        command_keys.rotate()
        command_keys.replace()
        command_keys.sign_envelope({"message_type": "command"}, HOST)
        assert start.call_count == 1  # rotation and replacement never re-run it
