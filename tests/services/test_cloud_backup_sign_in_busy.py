# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Apple refusing the SIGN-IN a run had to make is no download throttle
(production, 2026-12-29): the saved session ran out (icloudpd's 421), the
run signed in again with the password and Apple answered 503.  The account
reads "Needs sign-in" with a time not to press Connect before, and nothing
is retried by itself -- each try would be one more refused sign-in."""

# pylint: disable=redefined-outer-name,unused-argument

from datetime import timedelta

from backend.services import cloud_backup_jobs as cloud
from backend.services import cloud_backup_kind_tick as kind_tick
from backend.services import cloud_backup_kinds as kinds
from backend.services import cloud_backup_results as results
from backend.services import cloud_backup_tick as tick
from backend.services import cloud_backup_views as views
from tests.services.test_backup_results import (  # noqa: F401  # pylint: disable=unused-import
    _setup,
    sent,
)
from tests.services.test_cloud_backup import (  # noqa: F401  # pylint: disable=unused-import
    _enabled,
    _signed_in,
    vault,
)
from tests.services.test_cloud_backup_kinds import _account as _made_account
from tests.services.test_cloud_backup_kinds import _on

SIGN_IN_REFUSED = (
    "2026-12-29 09:00:00 INFO     Processing user: a@example.com\n"
    "2026-12-29 09:00:01 ERROR    Authentication required for Account. (421)\n"
    "2026-12-29 09:00:02 INFO     Apple iCloud is temporary refusing to serve icloudpd"
)
THROTTLED = (
    "2026-12-29 09:00:01 ERROR    Authentication required for Account. (421)\n"
    "2026-12-29 09:00:05 INFO     Authentication completed successfully\n"
    "2026-12-29 09:20:00 INFO     Apple iCloud is temporary refusing to serve icloudpd"
)
NEW_AGENT_MESSAGE = "Apple wants a new sign-in for this account, but is refusing ..."


def _finish(session, s, account, when, action=cloud.RECONCILE, **result):
    run = cloud.queue_account_run(session, account, action, "ops")
    results.record_result(session, s.nas.id, {"run_id": str(run.id), **result})
    run.queued_at = when - timedelta(minutes=5)
    run.finished_at = when
    session.commit()
    return run


def _old_agent(session, s, account, when, action=cloud.RECONCILE, detail=None):
    """How an agent older than "apple_sign_in_busy" reports it."""
    return _finish(session, s, account, when, action, status="failed",
                   exit_code=1, reason="apple_busy",
                   detail=detail or SIGN_IN_REFUSED,
                   message="Apple is limiting downloads")  # fmt: skip


def _new_agent(session, s, account, when, action=cloud.RECONCILE):
    return _finish(session, s, account, when, action, status="needs_sign_in",
                   exit_code=1, reason=tick.APPLE_SIGN_IN_BUSY,
                   detail=SIGN_IN_REFUSED, message=NEW_AGENT_MESSAGE)  # fmt: skip


def _account(session, enabled=True):
    s = _setup(session)
    _enabled(session, s)
    return s, _signed_in(session, s, enabled=enabled)


def test_an_older_agents_apple_busy_is_read_as_a_refused_sign_in(session, sent):
    s, account = _account(session)
    ended = cloud.now() - timedelta(minutes=10)
    run = _old_agent(session, s, account, ended)
    assert run.status == cloud.NEEDS_SIGN_IN
    assert cloud.parse_json(run.result)["reason"] == tick.APPLE_SIGN_IN_BUSY
    assert run.message == results.APPLE_SIGN_IN_BUSY_MESSAGE
    assert account.state == cloud.STATE_NEEDS_SIGN_IN
    shown = views.account_dict(session, account)
    assert shown["status"] == cloud.NEEDS_SIGN_IN
    assert shown["state_reason"] == tick.APPLE_SIGN_IN_BUSY
    assert shown["retry_at"] == (ended + timedelta(hours=1)).isoformat()
    assert views.summary(session)["needs_sign_in"] == 1


def test_nothing_is_retried_by_itself(session, sent):
    """Not after the cooldown, not on schedule: only the operator's Connect."""
    s, account = _account(session)
    ended = cloud.now() - timedelta(minutes=10)
    _new_agent(session, s, account, ended)
    assert tick.apple_retry_at(session, account) is None
    for later in (timedelta(hours=1), timedelta(hours=13), timedelta(days=3)):
        assert not tick.due(session, account, ended + later)


def test_each_refused_sign_in_in_a_row_doubles_the_wait(session, sent):
    """Pressing Connect early, refused again, pushes the time further out."""
    s, account = _account(session)
    start = cloud.now() - timedelta(days=2)
    waits = []
    for index, action in enumerate(
        (
            cloud.RECONCILE,
            cloud.CONNECT,
            cloud.CONNECT,
            cloud.DOWNLOAD,
            cloud.CONNECT,
            cloud.CONNECT,
        )
    ):
        when = start + timedelta(hours=index)
        _new_agent(session, s, account, when, action)
        waits.append(tick.sign_in_not_before(session, account) - when)
    assert waits == [timedelta(hours=h) for h in (1, 2, 4, 8, 12, 12)]


def test_an_older_agents_refused_connect_is_a_refused_sign_in(session, sent):
    s, account = _account(session)
    detail = "2026-12-29 09:00:02 INFO     Apple iCloud is temporary refusing to serve icloudpd"
    run = _old_agent(session, s, account, cloud.now(), cloud.CONNECT, detail)
    assert run.status == cloud.NEEDS_SIGN_IN
    assert account.session_created_at is None


def test_a_refusal_after_a_good_sign_in_is_still_the_download_cooldown(session, sent):
    s, account = _account(session)
    ended = cloud.now() - timedelta(minutes=10)
    run = _old_agent(session, s, account, ended, detail=THROTTLED)
    assert run.status == cloud.FAILED
    assert cloud.parse_json(run.result)["reason"] == tick.APPLE_BUSY
    shown = views.account_dict(session, account)
    assert shown["status"] == tick.COOLING_DOWN and shown["state_reason"] is None
    assert tick.due(session, account, ended + timedelta(hours=1))


def test_a_good_connect_ends_the_wait(session, sent):
    s, account = _account(session)
    _new_agent(session, s, account, cloud.now() - timedelta(hours=3))
    _finish(session, s, account, cloud.now(), cloud.CONNECT, status="ok", exit_code=0)
    assert account.state == cloud.STATE_OK
    assert tick.sign_in_not_before(session, account) is None
    shown = views.account_dict(session, account)
    assert shown["state_reason"] is None and shown["retry_at"] is None


def test_a_plain_needs_sign_in_has_no_wait(session, sent):
    s, account = _account(session)
    _finish(session, s, account, cloud.now(), status="needs_sign_in",
            reason="session_expired", message="Apple wants a new sign-in")  # fmt: skip
    shown = views.account_dict(session, account)
    assert shown["status"] == cloud.NEEDS_SIGN_IN
    assert shown["state_reason"] is None and shown["retry_at"] is None


def test_notes_from_icloud_wait_for_the_photos_sign_in(session, sent, vault):
    """Notes use the Photos sign-in: a scheduled run would be one more
    refused sign-in, so it waits for the operator's Connect."""
    s = _setup(session)
    _enabled(session, s)
    account = _made_account(session)
    account.session_created_at = cloud.now() - timedelta(days=1)
    _on(session, account, "notes")
    row = kinds.kind_row(session, account.id, "notes")
    now = cloud.now()
    assert kind_tick.due(session, account, row, now)
    _new_agent(session, s, account, now - timedelta(hours=1))
    assert kind_tick.waits_for_photos_sign_in(session, account, row)
    assert not kind_tick.due(session, account, row, now + timedelta(days=1))
    _finish(session, s, account, now, cloud.CONNECT, status="ok", exit_code=0)
    assert kind_tick.due(session, account, row, now + timedelta(days=1))
