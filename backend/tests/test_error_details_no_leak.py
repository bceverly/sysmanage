# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Server errors answer with a fixed, translated message and never the
exception's own text, which goes to the server log instead.

Each endpoint below used to put ``str(e)`` (a database error, an OpenBAO
error) into the response, untranslated.  Every test raises an exception
carrying a marker, then checks the response is the catalog's German text,
the marker is not in it, and the error IS in the log -- with its password
redacted, as every server log record is (backend/utils/log_redaction.py).
"""

# pylint: disable=missing-function-docstring,redefined-outer-name,protected-access

import logging
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

import polib
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from backend import i18n
from backend.api import antivirus_status, config_management, config_mgmt_runs
from backend.api import cve_refresh_settings, host_graylog, queue
from backend.auth.auth_bearer import require_authenticated_user
from backend.i18n import language_scope
from backend.services import dynamic_secrets, invitation_service
from backend.services import server_config_service
from backend.services.vault_service import VaultError
from backend.startup.language_middleware import RequestLanguageMiddleware
from backend.utils import log_redaction

SOURCE_LOCALES = Path(i18n.__file__).parent / "locales"
SECRET = "password=hunter2 at db.internal:5432"
# What the log keeps of it: the server redacts every record (ROADMAP 28.5).
LOGGED = "password=[REDACTED] at db.internal:5432"


@pytest.fixture(autouse=True, scope="module")
def redacted_logs():
    log_redaction.install()  # as the server does when logging is configured


@pytest.fixture(scope="module")
def compiled_catalogs(tmp_path_factory):
    root = tmp_path_factory.mktemp("locales")
    for po_path in SOURCE_LOCALES.glob("*/LC_MESSAGES/messages.po"):
        target = root / po_path.parent.relative_to(SOURCE_LOCALES)
        target.mkdir(parents=True)
        polib.pofile(str(po_path)).save_as_mofile(str(target / "messages.mo"))
    return root


@pytest.fixture(autouse=True)
def catalogs(compiled_catalogs, monkeypatch):
    monkeypatch.setattr(i18n, "_locale_dir", lambda: str(compiled_catalogs))
    monkeypatch.setattr(i18n, "TRANSLATIONS", {})


def _de(msgid):
    path = SOURCE_LOCALES / "de" / "LC_MESSAGES" / "messages.po"
    text = polib.pofile(str(path)).find(msgid).msgstr
    assert text and text != msgid
    return text


def _failing_sessionmaker():
    """A sessionmaker whose sessions fail on the first query."""
    factory = MagicMock()
    factory.return_value.__enter__.return_value.query.side_effect = RuntimeError(SECRET)
    return MagicMock(return_value=factory)


def _raises_german(call, status, msgid):
    with language_scope("de"), pytest.raises(HTTPException) as caught:
        call()
    assert caught.value.status_code == status
    assert caught.value.detail == _de(msgid)
    assert SECRET not in str(caught.value.detail)


def test_failed_messages_list_is_german_through_the_thread_pool(caplog):
    """GET /failed runs in a worker thread: the request's language must
    reach it (to_thread, not run_in_executor)."""
    app = FastAPI()
    app.include_router(queue.router, prefix="/api/queue")
    # The list resolves the user (its role decides whether bodies are shown).
    admin = MagicMock()
    admin.has_role.return_value = True
    app.dependency_overrides[require_authenticated_user] = lambda: admin
    app.add_middleware(RequestLanguageMiddleware)
    caplog.set_level(logging.ERROR)
    with patch.object(queue, "sessionmaker", _failing_sessionmaker()), patch.object(
        queue.db, "get_engine", MagicMock()
    ):
        client = TestClient(app)
        german = client.get("/api/queue/failed", headers={"Accept-Language": "de"})
        english = client.get("/api/queue/failed")
    assert german.status_code == english.status_code == 500
    assert german.json() == {"detail": _de("Failed to fetch failed messages")}
    assert english.json() == {"detail": "Failed to fetch failed messages"}
    assert SECRET not in german.text and SECRET not in english.text
    assert LOGGED in caplog.text and "hunter2" not in caplog.text


def _queue_admin_session():
    factory = MagicMock()
    user = factory.return_value.__enter__.return_value.query.return_value
    user.filter.return_value.first.return_value.has_role.return_value = True
    return MagicMock(return_value=factory)


def test_failed_messages_delete_error_and_success_message(caplog):
    caplog.set_level(logging.ERROR)
    broken = MagicMock()
    broken.query.side_effect = RuntimeError(SECRET)
    with patch.object(queue, "sessionmaker", _queue_admin_session()):
        _raises_german(
            lambda: queue.delete_failed_messages(["m1"], broken, "admin@example.com"),
            500,
            "Failed to delete failed messages",
        )
        broken.rollback.assert_called_once()
        assert LOGGED in caplog.text and "hunter2" not in caplog.text

        working = MagicMock()
        working.query.return_value.filter.return_value.delete.return_value = 3
        with language_scope("de"):
            body = queue.delete_failed_messages(["m1"], working, "admin@example.com")
    assert body["deleted_count"] == 3
    assert body["message"] == _de("Expired messages deleted: %d") % 3


def test_graylog_attachment_status_error(caplog):
    caplog.set_level(logging.ERROR)
    with patch.object(host_graylog, "request_sessionmaker", _failing_sessionmaker()):
        _raises_german(
            lambda: host_graylog.get_host_graylog_attachment(
                str(uuid.uuid4()), "admin@example.com"
            ),
            500,
            "Failed to fetch Graylog attachment status",
        )
    assert LOGGED in caplog.text and "hunter2" not in caplog.text


def test_configuration_push_error(caplog):
    caplog.set_level(logging.ERROR)
    request = config_management.ConfigUpdateRequest(config_data={}, push_to_all=True)
    with patch.object(config_management.db, "get_engine", MagicMock()), patch(
        "sqlalchemy.orm.sessionmaker", MagicMock()
    ), patch.object(
        config_management.config_push_manager,
        "push_config_to_all_agents",
        side_effect=RuntimeError(SECRET),
    ):
        _raises_german(
            lambda: config_management.push_configuration(request, "admin@example.com"),
            500,
            "Configuration push failed",
        )
    assert LOGGED in caplog.text and "hunter2" not in caplog.text


def test_antivirus_remove_error(caplog):
    caplog.set_level(logging.ERROR)
    tenant_db = MagicMock()
    tenant_db.query.side_effect = RuntimeError(SECRET)
    user = MagicMock(userid="admin@example.com")
    user.has_role.return_value = True
    with patch.object(antivirus_status.persistence_db, "get_engine", MagicMock()):
        _raises_german(
            lambda: antivirus_status.remove_antivirus(
                str(uuid.uuid4()), tenant_db, user
            ),
            500,
            "Failed to send the antivirus remove command",
        )
    assert LOGGED in caplog.text and "hunter2" not in caplog.text


def test_configuration_run_bad_id_and_missing_run_are_translated():
    _raises_german(
        lambda: config_mgmt_runs.get_config_profile_run("not-a-uuid", MagicMock()),
        400,
        "Invalid run ID format",
    )
    tenant_db = MagicMock()
    tenant_db.query.return_value.filter.return_value.first.return_value = None
    _raises_german(
        lambda: config_mgmt_runs.get_config_profile_run(str(uuid.uuid4()), tenant_db),
        404,
        "Configuration run not found",
    )


def test_dynamic_secret_vault_failure_is_503_without_openbao_text(caplog):
    caplog.set_level(logging.ERROR)
    vault = MagicMock()
    vault.return_value._make_request.side_effect = VaultError(SECRET)
    with patch.object(dynamic_secrets, "VaultService", vault), language_scope(
        "de"
    ), pytest.raises(dynamic_secrets.DynamicSecretError) as caught:
        dynamic_secrets.issue_lease(
            MagicMock(),
            kind=dynamic_secrets.LEASE_KINDS[0],
            backend_role="readonly",
            name="lease",
            ttl_seconds=None,
            issued_by_user_id=None,
        )
    assert caught.value.status == 503
    assert str(caught.value) == _de("Failed to store secret in vault")
    assert SECRET not in str(caught.value)
    assert LOGGED in caplog.text and "hunter2" not in caplog.text


def test_dynamic_secret_refusals_are_translated():
    with language_scope("de"), pytest.raises(dynamic_secrets.DynamicSecretError) as no:
        dynamic_secrets.issue_lease(
            MagicMock(),
            kind=dynamic_secrets.LEASE_KINDS[0],
            backend_role=" ",
            name="lease",
            ttl_seconds=None,
            issued_by_user_id=None,
        )
    assert (no.value.status, str(no.value)) == (400, _de("A backend role is required"))
    tenant_db = MagicMock()
    tenant_db.query.return_value.filter.return_value.first.return_value = None
    with language_scope("de"), pytest.raises(
        dynamic_secrets.DynamicSecretError
    ) as gone:
        dynamic_secrets.revoke_lease(tenant_db, lease_id=uuid.uuid4())
    assert (gone.value.status, str(gone.value)) == (404, _de("Lease not found"))


def test_invalid_server_role_is_translated():
    with language_scope("de"), pytest.raises(ValueError) as caught:
        server_config_service.set_server_role("bogus")
    expected = _de("Invalid server role %(role)s; must be one of: %(allowed)s")
    assert str(caught.value).startswith(expected.split("%(role)s", maxsplit=1)[0])
    assert "bogus" in str(caught.value)


def test_invitation_for_an_existing_user_is_translated():
    session = MagicMock()
    session.query.return_value.filter.return_value.first.return_value = object()
    with language_scope("de"), pytest.raises(invitation_service.InvitationError) as e:
        invitation_service.create_invitation(
            session, email="taken@example.com", invited_by=None
        )
    assert str(e.value) == _de("A user with that email already exists")


def test_cve_source_failure_names_the_source_not_the_error(caplog):
    caplog.set_level(logging.ERROR)
    outcome = {"sources": {}, "errors": [], "vulns": 0, "pkgs": 0}
    with patch.object(
        cve_refresh_settings.cve_refresh_service,
        "refresh_source_now",
        side_effect=RuntimeError(SECRET),
    ), language_scope("de"):
        cve_refresh_settings._refresh_each_source(MagicMock(), "nvd", None, outcome)
    expected = _de("Source %s failed; see the server log for details") % "nvd"
    assert outcome["errors"] == [expected]
    assert outcome["sources"]["nvd"] == {"status": "error", "error": expected}
    assert SECRET not in str(outcome)
    assert LOGGED in caplog.text and "hunter2" not in caplog.text
