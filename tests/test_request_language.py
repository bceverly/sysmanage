# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Every request is answered in its own Accept-Language.

The backend shipped 14 catalogs but answered every user in the server's
language: nothing ever chose a language per request.  Now the UI sends its
selected language on every call, backend/startup/language_middleware.py
binds it in a ContextVar for that request only, and ``_()`` resolves in it.
Machine-readable fields (``reason`` codes) stay English.
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import asyncio
from pathlib import Path

import httpx
import polib
import pytest
from fastapi import FastAPI, HTTPException

from backend import i18n
from backend.i18n import (
    _,
    get_language,
    language_scope,
    parse_accept_language,
    request_language,
)
from backend.startup.exception_handlers import register_exception_handlers
from backend.startup.language_middleware import RequestLanguageMiddleware

SOURCE_LOCALES = Path(i18n.__file__).parent / "locales"
NOT_FOUND = "User not found"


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


def _po(lang, msgid):
    path = SOURCE_LOCALES / lang / "LC_MESSAGES" / "messages.po"
    return polib.pofile(str(path)).find(msgid).msgstr


@pytest.mark.parametrize(
    "header, expected",
    [
        ("de-DE,de;q=0.9,en;q=0.8", "de"),
        ("en;q=0.5, ja;q=0.9", "ja"),
        ("fr;q=0, de", "de"),
        ("xx-YY, zh-CN;q=0.7", "zh_CN"),
        ("zh-TW", "zh_TW"),
        ("zh-Hant", "zh_TW"),
        ("zh-Hans-CN;q=0.9, zh-Hans;q=0.8", "zh_CN"),
        ("pt-BR", "pt"),
        ("de;q=abc, it", "it"),
        ("ko;Q=0.9", "ko"),
        ("es, ar", "es"),
        ("ar;q=0.1, es;q=0.1", "ar"),
    ],
)
def test_the_best_shipped_language_is_chosen(header, expected):
    assert parse_accept_language(header) == expected


@pytest.mark.parametrize(
    "header", [None, "", "*", "xx", "zh", "../../etc/passwd", "de;q=0", ",,,;"]
)
def test_no_usable_language_leaves_the_server_language(header):
    assert parse_accept_language(header) is None


def test_a_huge_header_is_cut_short():
    header = ",".join(["xx"] * 5000) + ",de"
    assert parse_accept_language(header) is None


def test_the_two_argument_form_still_wins():
    with language_scope("de"):
        assert _(NOT_FOUND) == _po("de", NOT_FOUND)
        assert _(NOT_FOUND, "fr") == _po("fr", NOT_FOUND)
        assert _(NOT_FOUND, "en") == NOT_FOUND
    assert get_language() == "en"
    assert request_language() is None


def _app():
    app = FastAPI()

    @app.get("/sleepy")
    async def sleepy():
        before = get_language()
        await asyncio.sleep(0.05)
        return {"before": before, "after": get_language(), "text": _(NOT_FOUND)}

    @app.get("/sync")
    def sync_route():
        return {"text": _(NOT_FOUND)}

    @app.get("/refused")
    async def refused():
        from backend.api.auth_mfa import (  # noqa: PLC0415
            _challenge_expired,
        )

        raise _challenge_expired()

    @app.get("/plain")
    async def plain():
        raise HTTPException(status_code=404, detail=_(NOT_FOUND))

    register_exception_handlers(app, [])
    app.add_middleware(RequestLanguageMiddleware)
    return app


def _client(app):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


def test_concurrent_requests_each_keep_their_own_language():
    app = _app()

    async def run():
        async with _client(app) as client:
            return await asyncio.gather(
                client.get("/sleepy", headers={"Accept-Language": "de-DE"}),
                client.get("/sleepy", headers={"Accept-Language": "ja"}),
                client.get("/sleepy"),
                client.get("/sync", headers={"Accept-Language": "zh-CN"}),
                client.get("/sync", headers={"Accept-Language": "ru"}),
            )

    german, japanese, default, chinese, russian = asyncio.run(run())
    assert german.json() == {
        "before": "de",
        "after": "de",
        "text": _po("de", NOT_FOUND),
    }
    assert japanese.json()["after"] == "ja"
    assert japanese.json()["text"] == _po("ja", NOT_FOUND)
    assert default.json() == {"before": "en", "after": "en", "text": NOT_FOUND}
    assert chinese.json()["text"] == _po("zh_CN", NOT_FOUND)
    assert russian.json()["text"] == _po("ru", NOT_FOUND)
    # Nothing leaks out of a request into the process.
    assert get_language() == "en"


def test_an_error_comes_back_in_german_with_its_code_in_english():
    async def run():
        async with _client(_app()) as client:
            return (
                await client.get("/refused", headers={"Accept-Language": "de"}),
                await client.get("/refused"),
                await client.get("/plain", headers={"Accept-Language": "de"}),
            )

    german, english, plain = asyncio.run(run())
    assert german.status_code == 401
    expected = _po("de", "MFA challenge expired -- please log in again.")
    assert expected and german.json()["detail"] == expected
    # The machine field is identical in every language.
    assert german.json()["reason"] == "mfa_challenge_expired"
    assert english.json() == {
        "detail": "MFA challenge expired -- please log in again.",
        "reason": "mfa_challenge_expired",
    }
    assert plain.json() == {"detail": "Benutzer nicht gefunden"}


def test_the_agent_websocket_is_never_translated():
    seen = {}

    async def inner(scope, _receive, _send):
        seen["language"] = get_language()

    middleware = RequestLanguageMiddleware(inner)
    scope = {"type": "websocket", "headers": [(b"accept-language", b"de")]}
    asyncio.run(middleware(scope, None, None))
    assert seen["language"] == "en"


def test_module_catalog_follows_the_request(tmp_path):
    lc = tmp_path / "de" / "LC_MESSAGES"
    lc.mkdir(parents=True)
    po = polib.POFile()
    po.metadata = {"Content-Type": "text/plain; charset=UTF-8"}
    po.append(polib.POEntry(msgid="Engine text", msgstr="Motortext"))
    po.save_as_mofile(str(lc / "eng.mo"))
    translate = i18n.module_translation("eng", str(tmp_path))
    assert translate("Engine text") == "Engine text"
    with language_scope("de"):
        assert translate("Engine text") == "Motortext"
