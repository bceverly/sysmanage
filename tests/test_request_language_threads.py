# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The request's language reaches work run with ``run_in_executor``.

``loop.run_in_executor`` does not copy context variables, so ``_()`` in the
worker thread used to answer in the server's language.  The endpoints now go
through ``run_in_executor_with_language``, which carries the language -- and
ONLY the language: the active tenant still does not cross into the thread
(those threads take an explicit tenant id, see
``backend/persistence/partitions.py``).
"""

# pylint: disable=missing-function-docstring,redefined-outer-name

import asyncio
import concurrent.futures
import logging
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import polib
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import i18n
from backend.api import tag
from backend.auth.auth_bearer import get_current_user
from backend.i18n import (
    _,
    get_language,
    request_language,
    run_in_executor_with_language,
    use_language,
)
from backend.persistence.tenant_context import (
    get_active_tenant,
    reset_active_tenant,
    set_active_tenant,
)
from backend.startup.language_middleware import RequestLanguageMiddleware

SOURCE_LOCALES = Path(i18n.__file__).parent / "locales"
# The exception text the answer must not carry and the log must.  Not
# secret-shaped: the server redacts passwords in every log record
# (backend/utils/log_redaction.py), so "password=..." never reaches the log.
SECRET = "db.internal:5432 refused the connection (marker 7f3a)"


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


def _catalog(language, msgid):
    path = SOURCE_LOCALES / language / "LC_MESSAGES" / "messages.po"
    text = polib.pofile(str(path)).find(msgid).msgstr
    assert text and text != msgid
    return text


async def _in_thread(language, fn, executor=None):
    """``fn`` run in a worker thread from a context speaking ``language``."""
    token = use_language(language)
    try:
        loop = asyncio.get_running_loop()
        return await run_in_executor_with_language(loop, executor, fn)
    finally:
        i18n.reset_language(token)


@pytest.mark.asyncio
async def test_the_worker_thread_speaks_the_request_language():
    text = await _in_thread("de", lambda: _("Host not found"))
    assert text == _catalog("de", "Host not found")


@pytest.mark.asyncio
async def test_a_plain_run_in_executor_does_not_and_that_is_why():
    """The bug this fixes: the plain call loses the language."""
    token = use_language("de")
    try:
        text = await asyncio.get_running_loop().run_in_executor(
            None, lambda: _("Host not found")
        )
    finally:
        i18n.reset_language(token)
    assert text == "Host not found"


@pytest.mark.asyncio
async def test_the_active_tenant_does_not_cross_into_the_thread():
    """Only the language travels: the tenant stays behind, as before."""
    tenant = set_active_tenant("tenant-a")
    try:
        language, active = await _in_thread(
            "de", lambda: (get_language(), get_active_tenant())
        )
    finally:
        reset_active_tenant(tenant)
    assert language == "de"
    assert active is None


@pytest.mark.asyncio
async def test_the_thread_forgets_the_language_afterwards():
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as one_thread:
        assert await _in_thread("de", request_language, one_thread) == "de"
        # The same thread, given plain work next, is back to no language.
        later = await asyncio.get_running_loop().run_in_executor(
            one_thread, request_language
        )
    assert later is None


@pytest.mark.asyncio
async def test_two_requests_in_different_languages_at_the_same_time():
    both_running = threading.Barrier(2, timeout=5)

    def work():
        both_running.wait()  # each thread waits for the other: truly concurrent
        return _("Host not found")

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        german, french = await asyncio.gather(
            _in_thread("de", work, pool), _in_thread("fr", work, pool)
        )
    assert german == _catalog("de", "Host not found")
    assert french == _catalog("fr", "Host not found")


def test_an_endpoint_error_from_the_thread_is_in_the_request_language(caplog):
    """GET /tags builds its answer in a worker thread: a failure there is
    answered in the request's language, without the exception's text."""
    app = FastAPI()
    app.include_router(tag.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: "admin@example.com"
    app.add_middleware(RequestLanguageMiddleware)
    caplog.set_level(logging.ERROR)
    failing = MagicMock()
    failing.return_value.return_value.__enter__.return_value.execute.side_effect = (
        RuntimeError(SECRET)
    )
    with patch.object(tag, "sessionmaker", failing), patch.object(
        tag.db_module, "get_engine", MagicMock()
    ):
        client = TestClient(app)
        german = client.get("/api/tags", headers={"Accept-Language": "de"})
        english = client.get("/api/tags")
    assert german.status_code == english.status_code == 500
    assert german.json() == {"detail": _catalog("de", "Failed to fetch tags")}
    assert english.json() == {"detail": "Failed to fetch tags"}
    assert SECRET not in german.text and SECRET not in english.text
    assert SECRET in caplog.text
