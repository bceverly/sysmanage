# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Mail the server sends a user is in the language that user reads.

A signed-in request's language is stored on the user
(``user.preferred_language``) and every email the server writes is composed
in its reader's language: the request's when the reader is asking, else the
stored one, else the server's.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import asyncio
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import httpx
import polib
import pytest
from fastapi import Depends, FastAPI

from backend import i18n
from backend.api import auth_mfa, password_reset
from backend.auth.auth_bearer import JWTBearer
from backend.auth.auth_handler import sign_jwt
from backend.i18n import _, language_scope
from backend.persistence import models
from backend.services import account_emails, backup_gone_notice, user_language
from backend.startup.language_middleware import RequestLanguageMiddleware

SOURCE_LOCALES = Path(i18n.__file__).parent / "locales"
LOCALES = ["ar", "de", "es", "fr", "hi", "it", "ja", "ko", "nl", "pt", "ru"]
LOCALES += ["zh_CN", "zh_TW"]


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
    user_language._KNOWN.clear()  # pylint: disable=protected-access


def _user(session, email, language=None):
    user = models.User(
        id=uuid.uuid4(),
        active=True,
        userid=email,
        hashed_password="x",
        is_admin=True,
        preferred_language=language,
    )
    session.add(user)
    session.commit()
    return user


def _stored(session, email):
    session.expire_all()
    return (
        session.query(models.User.preferred_language)
        .filter(models.User.userid == email)
        .scalar()
    )


def test_remember_stores_a_changed_supported_language(db_session):
    _user(db_session, "a@example.com")
    assert user_language.remember("a@example.com", "de") is True
    assert _stored(db_session, "a@example.com") == "de"
    assert user_language.remember("a@example.com", "de") is False
    assert user_language.remember("a@example.com", "../../etc") is False
    assert _stored(db_session, "a@example.com") == "de"


def _signed_in_app():
    app = FastAPI()

    @app.get("/thing")
    async def thing(_token=Depends(JWTBearer())):
        return {"ok": True}

    app.add_middleware(RequestLanguageMiddleware)
    return app


def _get(app, headers):
    async def run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            return await c.get("/thing", headers=headers)

    return asyncio.run(run())


def test_a_signed_in_request_stores_its_language(db_session, mock_config):
    _user(db_session, "b@example.com")
    token = sign_jwt("b@example.com")
    app = _signed_in_app()
    bearer = {"Authorization": f"Bearer {token}"}
    assert _get(app, bearer).status_code == 200
    assert _stored(db_session, "b@example.com") is None  # no header: untouched
    assert _get(app, {**bearer, "Accept-Language": "ja-JP"}).status_code == 200
    assert _stored(db_session, "b@example.com") == "ja"
    with patch.object(user_language, "remember") as remember:
        _get(app, {**bearer, "Accept-Language": "ja"})  # already known
        remember.assert_not_called()
    _get(app, {**bearer, "Accept-Language": "zh-TW"})
    assert _stored(db_session, "b@example.com") == "zh_TW"


def test_an_api_key_never_changes_anyones_language():
    with patch.object(user_language, "remember") as remember, language_scope("de"):
        from backend.auth.auth_bearer import (  # noqa: PLC0415
            _remember_language,
        )

        asyncio.run(_remember_language("smk_" + "a" * 40))
    remember.assert_not_called()


def test_mail_to_several_users_goes_out_in_each_ones_language(db_session):
    _user(db_session, "de@example.com", "de")
    _user(db_session, "ja@example.com", "ja")
    _user(db_session, "plain@example.com")
    sent = []
    ok = user_language.send_in_their_languages(
        db_session,
        ["de@example.com", "ja@example.com", "plain@example.com", "x@example.com"],
        lambda: (_("Backups of hosts that are gone"), _("host deleted")),
        lambda to, subject, body: sent.append((to, subject, body)) or True,
    )
    assert ok is True
    by_reader = {tuple(to): (subject, body) for to, subject, body in sent}
    de = polib.pofile(str(SOURCE_LOCALES / "de/LC_MESSAGES/messages.po"))
    ja = polib.pofile(str(SOURCE_LOCALES / "ja/LC_MESSAGES/messages.po"))
    assert by_reader[("de@example.com",)] == (
        de.find("Backups of hosts that are gone").msgstr,
        de.find("host deleted").msgstr,
    )
    assert (
        by_reader[("ja@example.com",)][0]
        == ja.find("Backups of hosts that are gone").msgstr
    )
    assert by_reader[("plain@example.com", "x@example.com")] == (
        "Backups of hosts that are gone",
        "host deleted",
    )


def test_a_backup_notice_reaches_each_manager_in_their_language(db_session):
    _user(db_session, "boss@example.com", "fr")
    mailer = MagicMock()
    mailer.is_enabled.return_value = True
    with patch("backend.services.email_service.email_service", mailer), patch(
        "backend.services.backup_escrow._backup_managers",
        return_value=["boss@example.com"],
    ):
        backup_gone_notice.mail(
            db_session, lambda: (_("Backups of hosts that are gone"), "body")
        )
    to, subject, _body = mailer.send_email.call_args.args[:3]
    assert to == ["boss@example.com"]
    fr = polib.pofile(str(SOURCE_LOCALES / "fr/LC_MESSAGES/messages.po"))
    assert subject == fr.find("Backups of hosts that are gone").msgstr


@pytest.mark.parametrize("kind", account_emails.KINDS)
@pytest.mark.parametrize("lang", LOCALES)
def test_every_account_email_is_translated(kind, lang):
    url = "https://sm.example/x?token=t&u=1"
    english = account_emails.compose(kind, url, None)
    subject, text, markup = account_emails.compose(kind, url, lang)
    assert subject != english[0] and text != english[1] and markup != english[2]
    assert url in text and "token=t&amp;u=1" in markup
    assert "%(" not in text


def test_operator_templates_are_used_as_written():
    templates = {"invitation": {"subject": "Custom", "text_body": "Go {accept_url}"}}
    subject, text, markup = account_emails.compose(
        "invitation", "https://u", "de", templates
    )
    assert subject == "Custom" and text == "Go https://u"
    assert "Einladung annehmen" in markup  # the part not replaced is built in


def test_forgot_password_mails_the_page_language_then_the_stored_one(
    db_session, mock_config
):
    user = _user(db_session, "reset@example.com", "it")
    request = MagicMock()
    with patch.object(password_reset, "send_password_reset_email") as send:
        password_reset.forgot_password(
            password_reset.ForgotPasswordRequest(email=user.userid), request
        )
        assert send.call_args.args[3] == "it"  # no page language: stored
        with language_scope("es"):
            password_reset.forgot_password(
                password_reset.ForgotPasswordRequest(email=user.userid), request
            )
        assert send.call_args.args[3] == "es"  # the asker's page wins


def test_the_reset_email_is_written_in_the_language_given(mock_config):
    mailer = MagicMock()
    mailer.is_enabled.return_value = True
    mailer.send_email.return_value = True
    with patch.object(password_reset, "email_service", mailer):
        assert password_reset.send_password_reset_email(
            "r@example.com", "tok", MagicMock(), "de"
        )
    kwargs = mailer.send_email.call_args.kwargs
    assert kwargs["subject"] == "Anfrage zum Zurücksetzen des Passworts"
    assert "tok" in kwargs["body"] and kwargs["body"].startswith("Hallo,")


@pytest.mark.parametrize(
    "body_language, page, stored, expected",
    [
        ("fr", "de", "ja", "fr"),  # the login page's explicit choice
        (None, "de", "ja", "de"),  # then the request's
        (None, None, "ja", "ja"),  # then what the user last used
        (None, None, None, None),  # then the server's
        ("xx", None, "ko", "ko"),  # an unusable choice is skipped
    ],
)
def test_the_mfa_email_code_language_order(body_language, page, stored, expected):
    user = SimpleNamespace(id="u", userid="m@example.com", preferred_language=stored)
    with patch.object(
        auth_mfa.mfa_service, "request_email_otp", return_value=True
    ) as send, patch.object(auth_mfa, "_audit"), language_scope(page):
        auth_mfa._send_email_code(  # pylint: disable=protected-access
            MagicMock(), user, MagicMock(), body_language
        )
    assert send.call_args.kwargs["language"] == expected


def test_a_remembered_language_is_rechecked_after_a_while(db_session, monkeypatch):
    _user(db_session, "w@example.com")
    clock = [1000.0]
    monkeypatch.setattr(user_language.time, "monotonic", lambda: clock[0])
    assert user_language.remember("w@example.com", "de") is True
    # Another worker stored a different language meanwhile.
    db_session.query(models.User).filter_by(userid="w@example.com").update(
        {"preferred_language": "en"}
    )
    db_session.commit()
    with language_scope("de"), patch.object(user_language, "remember") as remember:
        asyncio.run(user_language.remember_request_language("w@example.com"))
        remember.assert_not_called()  # trusted for a while
        clock[0] += user_language._KNOWN_SECONDS + 1  # pylint: disable=protected-access
        asyncio.run(user_language.remember_request_language("w@example.com"))
        remember.assert_called_once_with("w@example.com", "de")
