# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Per-request language through the real server app and a real user row.

* the server app answers in the request's Accept-Language (an expired
  MFA challenge comes back in German) and English stays the default;
* concurrent requests on the thread pool each keep their own language;
* machine fields (``reason`` codes) are the same in every language;
* the invitation and account emails are written in the language the
  reader uses, read from their stored ``preferred_language``.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

import polib
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import i18n
from backend.api import invitations
from backend.i18n import _, parse_accept_language
from backend.persistence import models
from backend.persistence.db import Base
from backend.services import user_language
from backend.services.platform_refusal import PlatformRefusal
from backend.startup.exception_handlers import register_exception_handlers
from backend.startup.language_middleware import RequestLanguageMiddleware

SOURCE_LOCALES = Path(i18n.__file__).parent / "locales"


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


def _po(lang, msgid):
    path = SOURCE_LOCALES / lang / "LC_MESSAGES" / "messages.po"
    return polib.pofile(str(path)).find(msgid).msgstr


@pytest.mark.parametrize(
    "header, expected",
    [
        ("de-AT, en;q=0.5", "de"),
        ("en-US,en;q=0.9", "en"),
        ("zh-CN,zh;q=0.9", "zh_CN"),
        ("nl;q=0.2, hi;q=0.8", "hi"),
        ("*", None),
        ("klingon", None),
        (None, None),
    ],
)
def test_header_parsing_and_fallback(header, expected):
    assert parse_accept_language(header) == expected


def _app():
    app = FastAPI()

    @app.get("/text")
    def text():
        return {"text": _("User not found")}

    @app.get("/refusal")
    def refusal():
        raise PlatformRefusal("not_on_this_platform", _("User not found"), "OpenBSD")

    @app.get("/missing")
    def missing():
        raise HTTPException(status_code=404, detail=_("User not found"))

    register_exception_handlers(app, [])
    app.add_middleware(RequestLanguageMiddleware)
    return app


def test_threadpool_requests_in_different_languages_do_not_mix():
    client = TestClient(_app())
    languages = ["de", "ja", "fr", "ko", "ru", "es", "it", "ar"] * 4

    def ask(lang):
        return lang, client.get("/text", headers={"Accept-Language": lang})

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(ask, languages))
    for lang, response in results:
        assert response.json()["text"] == _po(lang, "User not found"), lang
    assert client.get("/text").json()["text"] == "User not found"


def test_an_error_is_german_and_its_machine_fields_are_not():
    client = TestClient(_app())
    german = client.get("/refusal", headers={"Accept-Language": "de-DE"}).json()
    english = client.get("/refusal").json()
    assert german["detail"] == "Benutzer nicht gefunden"
    assert english["detail"] == "User not found"
    for field in ("reason", "platform"):
        assert german[field] == english[field]
    assert german["reason"] == "not_on_this_platform"
    missing = client.get("/missing", headers={"Accept-Language": "de"})
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Benutzer nicht gefunden"}


def _no_database():
    """The refusal comes before any query: no database is needed."""
    return MagicMock()


def test_the_server_app_answers_in_the_request_language():
    from backend.main import app  # noqa: PLC0415
    from backend.persistence.db import get_db  # noqa: PLC0415

    app.dependency_overrides[get_db] = _no_database
    try:
        client = TestClient(app)
        body = {"pending_token": "not-a-token"}
        path = "/api/auth/mfa/email/request"
        german = client.post(path, json=body, headers={"Accept-Language": "de"})
        english = client.post(path, json=body)
    finally:
        app.dependency_overrides.pop(get_db, None)
    assert german.status_code == english.status_code == 401
    message = "MFA challenge expired -- please log in again."
    assert english.json() == {"detail": message, "reason": "mfa_challenge_expired"}
    assert german.json() == {
        "detail": _po("de", message),
        "reason": "mfa_challenge_expired",
    }
    assert i18n.get_language() == "en"


@pytest.fixture
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def test_mail_uses_the_readers_stored_language(session):
    session.add(
        models.User(
            id=uuid.uuid4(),
            userid="leser@example.com",
            active=True,
            hashed_password="x",
            preferred_language="de",
        )
    )
    session.commit()
    assert user_language.stored_language(session, "leser@example.com") == "de"
    assert user_language.stored_language(session, "nobody@example.com") is None
    mailer = MagicMock()
    mailer.is_enabled.return_value = True
    mailer.send_email.return_value = True
    language = user_language.first_language(
        user_language.stored_language(session, "leser@example.com"), "fr"
    )
    with patch.object(invitations, "email_service", mailer), patch(
        "backend.config.config.get_config", return_value={"email": {}}
    ):
        assert invitations.send_invitation_email(
            "leser@example.com", "tok", MagicMock(), language
        )
    kwargs = mailer.send_email.call_args.kwargs
    assert kwargs["subject"] == "Sie wurden zu SysManage eingeladen"
    assert "accept-invitation#token=tok" in kwargs["body"]
    assert "Einladung annehmen" in kwargs["html_body"]
