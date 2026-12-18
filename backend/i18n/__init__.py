# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

import asyncio
import concurrent.futures
import contextlib
import contextvars
import functools
import gettext
import os
import re
from typing import Any, Callable, Iterator, List, Optional, Tuple

# Default language
DEFAULT_LANGUAGE = "en"

# The server's language: what ``_()`` uses when nothing chose another one
# (background work, agent traffic, a request with no usable Accept-Language).
CURRENT_LANGUAGE = DEFAULT_LANGUAGE

# Cache for loaded translation objects
TRANSLATIONS = {}

# The language of the work in progress: the request being served (set by
# backend/startup/language_middleware.py from Accept-Language) or an email
# being written for one user (``language_scope``).  A ContextVar, not a
# global, so two requests in different languages served at the same time
# never see each other's language.  None means the server's language.
_ACTIVE_LANGUAGE: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "sysmanage_active_language", default=None
)


def set_language(language: str) -> None:
    """Set the server's language: the one used when no request or email
    has chosen another.  Per-request languages go through
    ``use_language`` / ``language_scope`` instead."""
    global CURRENT_LANGUAGE  # pylint: disable=global-statement
    CURRENT_LANGUAGE = language


def get_language() -> str:
    """The language ``_()`` resolves to here: this request's or email's
    language when one is active, else the server's."""
    return _ACTIVE_LANGUAGE.get() or CURRENT_LANGUAGE


def request_language() -> Optional[str]:
    """The language the current request or email asked for, or None when
    none did (the caller then falls back to a stored preference or the
    server's language)."""
    return _ACTIVE_LANGUAGE.get()


def use_language(language: Optional[str]) -> contextvars.Token:
    """Make ``language`` the active language until ``reset_language``."""
    return _ACTIVE_LANGUAGE.set(language)


def reset_language(token: contextvars.Token) -> None:
    """Undo one ``use_language``."""
    _ACTIVE_LANGUAGE.reset(token)


@contextlib.contextmanager
def language_scope(language: Optional[str]) -> Iterator[None]:
    """Resolve every ``_()`` inside the block in ``language`` (None: the
    server's language).  For text written for one person outside their own
    request, such as an email to another user."""
    token = use_language(language)
    try:
        yield
    finally:
        reset_language(token)


def with_request_language(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap ``fn`` so that, wherever it runs, ``_()`` inside it speaks the
    language active HERE, at wrap time (the request's).

    For work handed to a worker thread with ``loop.run_in_executor``, which
    does not copy context variables: without this the thread would use the
    server's language.  Only the language travels.  The active-tenant
    ContextVar deliberately does NOT: those threads take an explicit tenant
    id from the request handler (see ``provisioned_tenant_ids`` in
    backend/persistence/partitions.py), which is why this is not
    ``asyncio.to_thread`` or ``contextvars.copy_context()``.
    """
    language = _ACTIVE_LANGUAGE.get()

    @functools.wraps(fn)
    def _run(*args: Any, **kwargs: Any) -> Any:
        token = _ACTIVE_LANGUAGE.set(language)
        try:
            return fn(*args, **kwargs)
        finally:
            _ACTIVE_LANGUAGE.reset(token)

    return _run


def run_in_executor_with_language(
    loop: asyncio.AbstractEventLoop,
    executor: Optional[concurrent.futures.Executor],
    fn: Callable[..., Any],
    *args: Any,
) -> asyncio.Future:
    """``loop.run_in_executor(executor, fn, *args)``, with the request's
    language (and nothing else from its context) carried into the thread.
    See ``with_request_language``."""
    return loop.run_in_executor(executor, with_request_language(fn), *args)


def _locale_dir() -> str:
    """The directory holding the compiled catalogs, one folder per locale."""
    return os.path.join(os.path.dirname(__file__), "locales")


# A browser or i18next language tag: "de", "de-DE", "zh_CN", "zh-TW".
_LANGUAGE_TAG = re.compile(r"^([A-Za-z]{2,3})(?:[-_]([A-Za-z]{2,4}))?\Z")


def supported_language(tag: Optional[str]) -> Optional[str]:
    """Map a client's language tag to a locale this server ships, or None.

    For text sent to one person (an email) in the language they chose in the
    UI.  ``zh-CN`` -> ``zh_CN``, ``de-DE`` -> ``de``; anything that is not a
    plain language tag, or names no shipped catalog, gives None, so a caller
    falls back to the server's language.  The tag is checked before it is
    ever used as a path, so it cannot name a file outside the catalog.
    """
    if not isinstance(tag, str):
        return None
    match = _LANGUAGE_TAG.match(tag.strip())
    if not match:
        return None
    base = match.group(1).lower()
    region = match.group(2)
    candidates = [f"{base}_{region.upper()}"] if region else []
    candidates.append(base)
    shipped = _shipped_locales()
    for candidate in candidates:
        candidate = _ALIASES.get(candidate, candidate)
        if candidate in shipped:
            return candidate
    return None


def _shipped_locales() -> frozenset:
    """The locales with a compiled catalog: the client's tag is compared with
    these names and never becomes part of a path itself."""
    root = _locale_dir()
    try:
        names = os.listdir(root)
    except OSError:
        return frozenset()
    return frozenset(
        name for name in names if os.path.isdir(os.path.join(root, name, "LC_MESSAGES"))
    )


# Chinese is shipped as two scripts: "zh-Hans" or "zh-SG" means Simplified,
# "zh-Hant", "zh-HK" or "zh-MO" Traditional.  A bare "zh" names neither, so
# it is not guessed at (the server's language is used instead).
_ALIASES = {
    "zh_HANS": "zh_CN",
    "zh_SG": "zh_CN",
    "zh_HANT": "zh_TW",
    "zh_HK": "zh_TW",
    "zh_MO": "zh_TW",
}

# At most this many Accept-Language entries are looked at: the header is
# client input, and a real browser sends a handful.
_MAX_ACCEPT_ENTRIES = 20


def _accept_entries(header: str) -> List[Tuple[float, int, str]]:
    """``(-q, position, tag)`` for each acceptable entry of the header."""
    entries = []
    for position, part in enumerate(header.split(",")[:_MAX_ACCEPT_ENTRIES]):
        tag, _sep, params = part.strip().partition(";")
        quality = 1.0
        for param in params.split(";"):
            name, _eq, value = param.strip().partition("=")
            if name.strip().lower() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        if tag and quality > 0:
            entries.append((-quality, position, tag.strip()))
    return entries


def parse_accept_language(header: Optional[str]) -> Optional[str]:
    """The best shipped locale for an ``Accept-Language`` header, or None.

    Entries are tried in order of their ``q`` value (ties keep the
    client's order); ``q=0`` and ``*`` are never chosen.  Each entry goes
    through ``supported_language``, so ``de-DE`` gives ``de`` and
    ``zh-CN`` gives ``zh_CN``.  None when nothing matches: the caller
    falls back to the server's language.
    """
    if not header:
        return None
    for _quality, _position, tag in sorted(_accept_entries(header[:1024])):
        language = supported_language(tag)
        if language:
            return language
    return None


def get_translation(language: Optional[str] = None) -> gettext.GNUTranslations:
    """Get translation object for the specified language."""
    if language is None:
        language = get_language()

    if language not in TRANSLATIONS:
        try:
            translation = gettext.translation("messages", _locale_dir(), [language])
            TRANSLATIONS[language] = translation
        except FileNotFoundError:
            # Fall back to no translation (English)
            TRANSLATIONS[language] = gettext.NullTranslations()

    return TRANSLATIONS[language]


def _(message: str, language: Optional[str] = None) -> str:
    """Translate a message.

    NOTE: ``language`` is the SECOND positional argument.  This is NOT the
    i18next ``t(key, englishDefault)`` signature the frontend uses -- passing
    English there asks gettext for a locale by that name, which falls back to
    ``NullTranslations`` and returns the msgid verbatim.  ``make lint`` gates
    against it (``scripts/i18n_check_msgid_style.py``).

    With no ``language`` the message is resolved in ``get_language()``: the
    current request's language, else the server's.  So call ``_()`` when
    the text is needed, never at import time (see ``N_``).
    """
    translation = get_translation(language)
    return translation.gettext(message)


def stored_message(text: Optional[str]) -> Optional[str]:
    """Translate a message the server stored as its English msgid.

    A status or error column the UI shows holds a fixed message marked with
    ``N_()`` (never an exception's text, which goes to the log), so it is
    translated when it is READ, in the reader's language.  Text that is not
    one of ours (a host's own output) comes back unchanged.
    """
    # i18n: dynamic -- stored N_() msgids, extracted where they are marked
    return _(text) if text else text


def N_(message: str) -> str:  # NOSONAR  # pylint: disable=invalid-name
    """Mark a string for extraction WITHOUT translating it yet.

    (The name is not snake_case on purpose, hence the suppressions above:
    ``N_`` is the GNU gettext convention for a no-op extraction marker and
    is recognized by xgettext, pybabel, poedit and every translator tool.
    Renaming it would also mean changing ``--keyword=N_`` / ``-k N_`` in
    the extractors, and would make the code less recognizable, not more.)

    The standard gettext idiom for deferred translation.  ``xgettext`` only
    ever sees string *literals*, so a message held in a module constant::

        _MIRROR_NOT_FOUND = "Mirror not found"
        ...
        raise HTTPException(404, detail=_(_MIRROR_NOT_FOUND))

    is never extracted, never lands in a catalog, and therefore renders English
    in all 13 locales forever -- silently, because no gate can miss a msgid that
    was never extracted.  A 2026-08-05 audit found 15 such constants feeding 48
    call sites.

    Wrapping the DEFINITION in ``N_`` puts the text in the .pot (xgettext is
    passed ``--keyword=N_``) while leaving the value an ordinary string; the
    ``_()`` at the call site then resolves it against the request's locale::

        _MIRROR_NOT_FOUND = N_("Mirror not found")

    Translating at definition time instead would bind the module-import
    locale, which is exactly wrong for a per-request server.
    """
    return message


def ngettext(
    singular: str, plural: str, count: int, language: Optional[str] = None
) -> str:
    """Translate a message with plural forms."""
    translation = get_translation(language)
    return translation.ngettext(singular, plural, count)


def module_translation(domain: str, localedir: str):
    """Return a ``_``-style translator bound to a Pro+ module's OWN catalog.

    Pro+ engine modules are compiled ``.so`` files downloaded from the license
    server; their translatable strings live in a gettext catalog that ships in
    the plugin bundle at ``<localedir>/<lang>/LC_MESSAGES/<domain>.mo`` -- NOT in
    the OSS ``messages`` domain compiled into this server.  The returned callable
    resolves each string against THAT catalog in the current request's
    language (the same ``get_language()`` the core ``_()`` uses), so a module
    string is localized per-request exactly like a core string.  Translations are
    cached per language.  Missing catalog/locale falls back to the English
    source, so an un-translated or absent module catalog is safe (never raises).

    The module loader injects the result after import (see ModuleLoader); a
    module declares an English-identity default so it also works standalone::

        _ = lambda s: s                     # default in the module
        def set_translator(fn): global _; _ = fn
        ...
        _("Apply security updates immediately")
    """
    cache: dict = {}

    def _translate(message: str, language: Optional[str] = None) -> str:
        lang = language if language is not None else get_language()
        translation = cache.get(lang)
        if translation is None:
            try:
                translation = gettext.translation(domain, localedir, [lang])
            except OSError:  # FileNotFoundError is an OSError subclass
                translation = gettext.NullTranslations()
            cache[lang] = translation
        return translation.gettext(message)

    return _translate
