# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The emailed MFA code is written in the login page's language.

Every shipped locale must keep the code itself and its expiry visible and
unambiguous: the code alone on its own line, the expiry the same number the
server enforces.
"""

from pathlib import Path
from unittest.mock import MagicMock

import polib
import pytest

from backend import i18n
from backend.i18n import supported_language
from backend.services import mfa_service

LOCALES = [
    "ar",
    "de",
    "es",
    "fr",
    "hi",
    "it",
    "ja",
    "ko",
    "nl",
    "pt",
    "ru",
    "zh_CN",
    "zh_TW",
]
ENGLISH_SUBJECT = "Your SysManage verification code"
CODE = "042917"
SOURCE_LOCALES = Path(i18n.__file__).parent / "locales"


@pytest.fixture(scope="module")
def compiled_catalogs(tmp_path_factory):
    """The committed .po compiled to .mo (the .mo is built, never committed)."""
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


@pytest.mark.parametrize(
    "tag, expected",
    [
        ("de", "de"),
        ("de-DE", "de"),
        ("DE", "de"),
        ("zh-CN", "zh_CN"),
        ("zh_tw", "zh_TW"),
        ("pt-BR", "pt"),
        ("en", "en"),
        (" fr ", "fr"),
    ],
)
def test_a_shipped_language_is_recognized(tag, expected):
    assert supported_language(tag) == expected


@pytest.mark.parametrize(
    "tag",
    [None, "", "xx", "zh", "../../etc", "de/../../x", "de-DE-x-private", "123"],
)
def test_anything_else_falls_back_to_the_server_language(tag):
    assert supported_language(tag) is None


@pytest.mark.parametrize("lang", LOCALES)
def test_every_locale_is_translated_and_keeps_the_code_and_expiry(lang):
    subject, body = mfa_service.email_otp_message(CODE, lang)
    english_subject, english_body = mfa_service.email_otp_message(CODE, "en")
    assert subject != english_subject, f"{lang} subject is still English"
    assert body != english_body, f"{lang} body is still English"
    lines = body.split("\n")
    # The code stands alone on its own line, exactly once.
    assert [line.strip() for line in lines].count(CODE) == 1
    assert body.count(CODE) == 1
    expiry = str(mfa_service._EMAIL_OTP_LIFETIME_MINUTES)
    assert expiry in body
    assert "%(" not in body and "%(" not in subject


def test_the_german_email_reads_correctly():
    subject, body = mfa_service.email_otp_message(CODE, "de")
    assert subject == "Ihr SysManage-Bestätigungscode"
    assert body == (
        "Ihr SysManage-Bestätigungscode lautet:\n\n"
        f"    {CODE}\n\n"
        "Dieser Code läuft in 10 Minuten ab und kann nur einmal verwendet "
        "werden.\n\n"
        "Wenn Sie diesen Code nicht angefordert haben, können Sie diese "
        "E-Mail ignorieren."
    )


def test_english_is_the_default():
    subject, body = mfa_service.email_otp_message(CODE)
    assert subject == ENGLISH_SUBJECT
    assert body.startswith("Your SysManage verification code is:\n\n")
    assert "This code expires in 10 minutes and can only be used once." in body


def _send(language):
    captured = {}

    def fake_send(to_addresses, subject, body):
        captured.update(to=to_addresses, subject=subject, body=body)
        return True

    session = MagicMock()
    session.query.return_value.filter.return_value.all.return_value = []
    sent = mfa_service.request_email_otp(
        session,
        user_id="user-1",
        user_email="user@example.com",
        email_send_fn=fake_send,
        language=language,
    )
    assert sent is True
    return captured


def test_the_request_sends_the_email_in_the_page_language():
    captured = _send("fr-FR")
    assert captured["subject"] == "Votre code de vérification SysManage"
    assert "Ce code expire dans 10 minutes" in captured["body"]


def test_an_unknown_language_sends_the_server_language():
    captured = _send("../../etc/passwd")
    assert captured["subject"] == ENGLISH_SUBJECT
