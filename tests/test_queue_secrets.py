# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Secret-bearing queue messages lose their body once they settle (2026-12-22).

A lab proof found delivered ``apply_deployment_plan`` rows keeping the
rendered automation script, a secret parameter's value in clear, for up to
seven days.  These pin the generic mechanism (``backend/websocket/
queue_secrets.py``): flagged on enqueue, kept while waiting, scrubbed at a
final status and by the expiry pass, the envelope id and command type kept.
"""

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from backend.persistence.models import Host, MessageQueue
from backend.websocket import queue_secrets
from backend.websocket.queue_manager import (
    QueueDirection,
    QueueStatus,
    server_queue_manager,
)

SECRET = "s3cr3t-value-that-must-go"


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _host(session):
    host = Host(id=str(uuid4()), fqdn=f"{uuid4().hex[:8]}.example.com", active=True,
                approval_status="approved")  # fmt: skip
    session.add(host)
    session.commit()
    return host


def _plan_message(message_id):
    return {
        "message_type": "command",
        "message_id": message_id,
        "data": {
            "command_type": "apply_deployment_plan",
            "parameters": {"plan": {"steps": [{"script": f"echo {SECRET}"}]}},
        },
    }


def _enqueue(session, host, body, **kwargs):
    message_id = body.get("message_id") or str(uuid4())
    server_queue_manager.enqueue_message(
        message_type="command",
        message_data=body,
        direction=QueueDirection.OUTBOUND,
        host_id=host.id,
        message_id=message_id,
        db=session,
        **kwargs,
    )
    session.commit()
    return message_id


def _row(session, message_id):
    session.expire_all()
    return session.query(MessageQueue).filter_by(message_id=message_id).first()


# --- classification ---------------------------------------------------------


def test_a_deployment_plan_carries_secrets():
    assert queue_secrets.carries_secrets(_plan_message("m"))


def test_a_secret_named_key_anywhere_carries_secrets():
    body = {
        "data": {"command_type": "x", "parameters": {"nested": [{"password": "pw"}]}}
    }
    assert queue_secrets.carries_secrets(body)
    assert queue_secrets.carries_secrets(
        {"data": {"command_type": "ubuntu_pro_attach", "parameters": {}}}
    )


def test_ordinary_commands_and_empty_secret_keys_do_not():
    assert not queue_secrets.carries_secrets(
        {"data": {"command_type": "apply_updates", "parameters": {"packages": ["a"]}}}
    )
    # An empty value, a flag or a fingerprint is not a secret.
    assert not queue_secrets.carries_secrets(
        {"data": {"parameters": {"password": "", "password_never_expires": True,
                                 "token_sha256": "abc"}}}  # fmt: skip
    )
    assert not queue_secrets.carries_secrets("not a dict")


def test_the_marker_keeps_ids_and_command_type_only():
    kept = queue_secrets.marker(json.dumps(_plan_message("env-1")))
    assert kept["message_id"] == "env-1"
    assert kept["data"] == {"command_type": "apply_deployment_plan"}
    assert kept["redacted"] is True
    assert SECRET not in json.dumps(kept)
    assert queue_secrets.marker("{broken")["redacted"] is True


# --- the queue ----------------------------------------------------------------


def test_enqueue_flags_and_a_waiting_message_keeps_its_body(session):
    host = _host(session)
    message_id = _enqueue(session, host, _plan_message(str(uuid4())))
    row = _row(session, message_id)
    assert row.carries_secrets is True
    assert SECRET in row.message_data  # still has to be delivered

    server_queue_manager.mark_sent(message_id, db=session)
    session.commit()
    row = _row(session, message_id)
    assert row.status == QueueStatus.SENT
    assert SECRET in row.message_data  # may still be resent


def test_an_explicit_flag_is_honored(session):
    host = _host(session)
    body = {"message_id": str(uuid4()), "data": {"command_type": "noop_command"}}
    message_id = _enqueue(session, host, body, carries_secrets=True)
    assert _row(session, message_id).carries_secrets is True


def test_an_ordinary_command_is_not_flagged(session):
    host = _host(session)
    body = {"message_id": str(uuid4()), "data": {"command_type": "apply_updates"}}
    message_id = _enqueue(session, host, body)
    assert _row(session, message_id).carries_secrets is False


def test_acknowledgment_scrubs_the_body(session):
    host = _host(session)
    message_id = _enqueue(session, host, _plan_message(str(uuid4())))
    server_queue_manager.mark_sent(message_id, db=session)
    server_queue_manager.mark_acknowledged(message_id, db=session)
    session.commit()
    row = _row(session, message_id)
    assert row.status == QueueStatus.COMPLETED
    assert SECRET not in row.message_data
    assert row.carries_secrets is False
    kept = json.loads(row.message_data)
    assert kept["message_id"] == message_id
    assert kept["data"]["command_type"] == "apply_deployment_plan"


def test_a_result_scrubs_the_body(session):
    host = _host(session)
    message_id = _enqueue(session, host, _plan_message(str(uuid4())))
    server_queue_manager.mark_sent(message_id, db=session)
    assert server_queue_manager.complete_on_result(message_id, host.id, session)
    session.commit()
    assert SECRET not in _row(session, message_id).message_data


def test_permanent_failure_scrubs_but_a_retry_keeps_the_body(session):
    host = _host(session)
    message_id = _enqueue(session, host, _plan_message(str(uuid4())))
    server_queue_manager.mark_failed(message_id, "boom", retry=True, db=session)
    session.commit()
    row = _row(session, message_id)
    assert row.status == QueueStatus.PENDING
    assert SECRET in row.message_data

    server_queue_manager.mark_failed(message_id, "boom", retry=False, db=session)
    session.commit()
    row = _row(session, message_id)
    assert row.status == QueueStatus.FAILED
    assert SECRET not in row.message_data


def test_a_late_acknowledgment_of_a_failed_message_still_matches(session):
    """The marker keeps the envelope id, so a late result still closes it."""
    host = _host(session)
    message_id = _enqueue(session, host, _plan_message(str(uuid4())))
    server_queue_manager.mark_failed(message_id, "boom", retry=False, db=session)
    session.commit()
    assert server_queue_manager.mark_acknowledged(message_id, db=session)
    session.commit()
    assert _row(session, message_id).status == QueueStatus.COMPLETED


def test_the_expiry_pass_scrubs_expired_and_bulk_completed_rows(session):
    host = _host(session)
    old = _enqueue(session, host, _plan_message(str(uuid4())))
    row = _row(session, old)
    row.created_at = _now() - timedelta(hours=3)
    done = _enqueue(session, host, _plan_message(str(uuid4())))
    waiting = _enqueue(session, host, _plan_message(str(uuid4())))
    session.commit()
    # mark_completed is a bulk UPDATE: the body stays until the expiry pass.
    server_queue_manager.mark_completed(done, db=session)
    session.commit()

    server_queue_manager.expire_old_messages(session)
    session.commit()

    assert _row(session, old).status == QueueStatus.EXPIRED
    assert SECRET not in _row(session, old).message_data
    assert SECRET not in _row(session, done).message_data
    assert SECRET in _row(session, waiting).message_data


def test_body_for_display_redacts_a_flagged_row():
    row = MessageQueue(
        message_data=json.dumps(_plan_message("e")), carries_secrets=True
    )
    assert SECRET not in json.dumps(queue_secrets.body_for_display(row))
    row = MessageQueue(message_data='{"a": 1}', carries_secrets=False)
    assert queue_secrets.body_for_display(row) == {"a": 1}
