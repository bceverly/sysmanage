# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Text guards and markup handling for the translation service.

Split out of ``translate_service.py`` to keep that module under the
1000-line limit.  Everything here is pure string work -- no Ollama, no HTTP:
the locale table, the placeholder and script guards that judge a model's
answer, the correction notes that tell a retry what went wrong, markup
masking, and sentence segmentation.  ``translate_service`` imports the names
it uses, so ``translate_service._placeholders_ok`` and friends still resolve.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Dict, List, Tuple

# The 13 non-English locales SysManage ships (matches assets/locales and the
# backend/agent gettext catalogs).  Keys are our locale codes; values are the
# human language names the LLM is prompted with.
LANGUAGES: Dict[str, str] = {
    "ar": "Arabic",
    "de": "German",
    "es": "Spanish",
    "fr": "French",
    "hi": "Hindi",
    "it": "Italian",
    "ja": "Japanese",
    "ko": "Korean",
    "nl": "Dutch",
    "pt": "Portuguese",
    "ru": "Russian",
    "zh_CN": "Simplified Chinese",
    "zh_TW": "Traditional Chinese",
}

# Tokens that MUST appear verbatim in a translation: interpolation placeholders,
# template vars, printf specifiers, HTML tags and entities.  Used to verify the
# model didn't drop/alter one (a 14b model occasionally drops e.g. {{count}} in a
# lower-resource language).  Ordered so the most specific form matches first.
# NB: the {{...}} form uses [^{}] rather than .*? so a match can't overlap
# braces -- .*? there backtracks polynomially on adversarial input (ReDoS).
# Every quantifier below is UPPER-BOUNDED: this regex runs via ``findall`` over
# uncontrolled translation text, and an unbounded terminator-seeking branch
# (e.g. ``[^}]+\}`` or ``[a-zA-Z]+;``) with no terminator is O(n^2) across all
# start positions (CodeQL py/polynomial-redos).  Bounding the repeats caps the
# per-position work to a constant; the bounds are far larger than any real
# placeholder / tag / HTML entity, so extraction is unchanged in practice.
_PLACEHOLDER_RE = re.compile(
    # A WHOLE <code> span, content included: a command, path or UI label the
    # reader must type or find verbatim.  Masking only the tags left the inside
    # exposed and the model translated it (/sys/class/dmi/id, "To Be Filled By
    # O.E.M.", measured 2026-10-11).  As one token it is masked as one marker,
    # and the placeholder guard then demands it back byte-for-byte.
    r"<code\b[^<>]{0,200}>[^<]{0,500}</code>"
    r"|\{\{[^{}]{0,200}\}\}"  # {{ name }}  (i18next / handlebars)
    r"|\$\{[^}]{1,200}\}"  # ${VAR}
    r"|\{[^{}]{0,200}\}"  # { name } { 0 }  (ICU / .NET / python)
    r"|%\d{1,9}\$[sdfgex]"  # %1$s
    r"|%\(\w{1,100}\)[sdfgexr]"  # %(name)s
    r"|%[sdfgexr%]"  # %s %d %%
    r"|\$[A-Za-z_]\w{0,100}"  # $VAR
    r"|</?[A-Za-z][^>]{0,1000}>"  # <tag ...>  </tag>  <br/>
    r"|&[a-zA-Z]{1,40};|&#\d{1,10};"  # &mdash;  &#8212;
)


def _placeholders_ok(src: str, translated: str) -> bool:
    """True iff ``translated`` carries EXACTLY the placeholders/tags/entities
    of ``src`` -- none dropped and none invented.

    The check used to be one-directional ("did every source token survive?"),
    which let an INVENTED placeholder through: the model returned
    ``'{{days}} الدرة إون ال{{at}}'`` for ``'{{days}} day(s) ago'``, the
    required ``{{days}}`` was present, so the guard passed and a bogus
    ``{{at}}`` reached the locale file -- surfacing hours later as a
    ``make i18n-placeholders`` failure. Counted as a multiset so a token
    duplicated in the translation is caught too (the same bug appeared in the
    .po catalogs as a doubled ``%s``, which raises TypeError at runtime).
    """
    return Counter(_PLACEHOLDER_RE.findall(src)) == Counter(
        _PLACEHOLDER_RE.findall(translated)
    )


# Locales whose output must be written in a specific Unicode script.  The model
# is prompted with the target language but sometimes answers in a DIFFERENT one
# -- and nothing here noticed, so it was returned and written to the locale file.
# Real damage, found 2026-08-05: the Arabic locale held Chinese in 52 places in
# the frontend, 21 more in the backend catalogs and 363 in the docs; Hindi held
# Korean and Japanese. Every wrong language observed was one of our own 13
# targets, i.e. the model drifting between them rather than emitting noise.
_EXPECTED_SCRIPT = {
    "ar": ("ARABIC",),
    "hi": ("DEVANAGARI",),
    "ru": ("CYRILLIC",),
    "ja": ("CJK", "HIRAGANA", "KATAKANA"),
    "ko": ("HANGUL", "CJK"),
    "zh_CN": ("CJK",),
    "zh_TW": ("CJK",),
}
_SCRIPT_TAGS = (
    "ARABIC",
    "DEVANAGARI",
    "CYRILLIC",
    "HANGUL",
    "HIRAGANA",
    "KATAKANA",
    "CJK",
    "LATIN",
)


# Advertised on /health so a deploy is verifiable.  Add a name here whenever a
# new output guard lands, so `curl .../health` distinguishes builds.
# "untranslated" is opt-in per request (require_change) -- advertised so a
# deploy is verifiable, same as the other two.
SERVICE_GUARDS = ("placeholders", "language", "untranslated", "english", "shape")


def _scripts_used(text: str) -> set:
    """Unicode scripts present in ``text``, ignoring Latin.

    Latin is excluded because a correct translation legitimately carries
    product names, CLI snippets and acronyms in Latin script.
    """
    found = set()
    for ch in text:
        if not ch.isalpha():
            continue
        try:
            name = unicodedata.name(ch)
        except ValueError:
            continue
        for tag in _SCRIPT_TAGS:
            if name.startswith(tag) or tag in name.split()[0:2]:
                found.add(tag)
                break
    return found - {"LATIN"}


def _language_ok(lang_code: str, translated: str) -> bool:
    """True unless the answer contains a script this locale never uses.

    Rewritten 2026-08-14.  This used to ask "is ANY expected script present?"::

        return not used or bool(used & set(expected))

    which passes a MIXED answer -- mostly-correct Arabic with Chinese spliced
    into the middle intersects {ARABIC} and sails through.  That is precisely
    what this model produces when it loses the thread on a long string, and 410
    such values had accumulated in sysmanage-docs (ar 275, hi 50, de 40, ru 16,
    es 13, fr 9, pt 4, nl 2, it 1) before anything noticed, including one
    carrying the model's own commentary ("your answer seems to deviate from the
    task requirements") as if it were prose.

    So the question is now the opposite one: is any script present that this
    locale never uses?  Latin is already excluded by _scripts_used, so product
    names and paths still pass.

    A locale with no expectation (the Latin-script targets) now means EXACTLY
    that -- no non-Latin script at all.  Those locales were previously exempt
    from this guard entirely, which is how German picked up 40 Chinese values.
    Telling French from Spanish still needs real language ID and is still out
    of scope; this only catches a different alphabet, which is unambiguous.
    """
    expected = set(_EXPECTED_SCRIPT.get(lang_code) or ())
    used = _scripts_used(translated)
    return not used - expected


# Lone/unpaired UTF-16 surrogate code points (U+D800-U+DFFF).  The LLM
# occasionally emits one (e.g. a half-formed character or a broken \uDXXX JSON
# escape); ``json.loads`` accepts it into a Python str, but it CANNOT be UTF-8
# encoded, so FastAPI/pydantic crashes serializing the response
# (PydanticSerializationError: surrogates not allowed).  Strip them so the
# string is always valid UTF-8 -- any resulting degradation is caught by the
# placeholder guard / English fallback downstream.
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def _strip_surrogates(text: str) -> str:
    return _SURROGATE_RE.sub("", text) if text else text


def _correction_note(reason: str, src: str, lang_code: str) -> str:
    """A specific instruction for the retry, naming what went wrong.

    Sampling runs at ``temperature: 0``, so re-sending the SAME prompt is
    deterministic -- the retry reproduced the identical bad answer by
    construction and every failure burned a second GPU call for nothing.
    Changing the prompt is what makes the second attempt a real attempt.
    """
    language = LANGUAGES[lang_code]
    if reason == "markers":
        count = len(_PLACEHOLDER_RE.findall(src))
        return (
            "Your previous answer contained a ⟦n⟧ marker that was not in the "
            f"input. The input has exactly {count} marker(s), numbered ⟦0⟧ to "
            f"⟦{max(count - 1, 0)}⟧. Reproduce those and only those -- do not "
            "renumber them and do not add new ones."
        )
    if reason == "placeholders":
        want = Counter(_PLACEHOLDER_RE.findall(src))
        tokens = ", ".join(
            f"{tok!r}" + (f" (x{n})" if n > 1 else "")
            for tok, n in sorted(want.items())
        )
        return (
            "Your previous answer did not reproduce the non-translatable tokens "
            "correctly. The translation MUST contain exactly these tokens, "
            f"byte-for-byte, no more and no fewer: {tokens}. Translate only the "
            "prose around them; copy every tag, entity and placeholder verbatim."
        )
    if reason == "language":
        scripts = " or ".join(_EXPECTED_SCRIPT.get(lang_code, ("the target script",)))
        return (
            f"Your previous answer was NOT in {language}. Answer in {language}, "
            f"written in the {scripts} script. Do not answer in any other language."
        )
    if reason == "shape":
        return (
            "Your previous answer was not a plain translation. Return each "
            f"translation as ONE {language} string -- never a list or a pair "
            "with the English, never a bracketed note -- and use ASCII hyphens, "
            "not en or em dashes."
        )
    if reason == "english":
        return (
            "Your previous answer left ordinary English words in it. Translate "
            f"the WHOLE sentence into {language}; keep only product names, code, "
            "commands, paths and placeholders in English."
        )
    if reason == "untranslated":
        return (
            "Your previous answer was identical to the English input. The caller "
            "has already filtered out the strings that are meant to stay English, "
            f"so this one IS translatable -- give the {language} translation."
        )
    return ""


# Markup masking.  The model is asked to reproduce every tag, entity and
# placeholder byte-for-byte, and on a long, tag-dense docs paragraph it reliably
# fails: it translates the text inside <code>, drops an </em>, or re-orders
# attributes, and the placeholder guard then rejects an otherwise good
# translation.  Masking replaces each token with a short opaque marker BEFORE
# the model sees it and restores the exact original afterwards, so tag fidelity
# stops depending on the model at all -- it only has to carry a marker through,
# which it is far better at.
#
# The marker uses mathematical white square brackets: not present in any source
# string, not a word in any target language, and visually distinct enough that a
# model does not try to translate or "correct" it.
_MASK_RE = re.compile(r"⟦\s*(\d{1,3})\s*⟧")


def _mask_markup(text: str) -> Tuple[str, List[str]]:
    """``(masked_text, originals)`` -- every placeholder/tag replaced by ⟦n⟧."""
    originals: List[str] = []

    def swap(match: re.Match) -> str:
        originals.append(match.group(0))
        return f"⟦{len(originals) - 1}⟧"

    return _PLACEHOLDER_RE.sub(swap, text), originals


def _unmask_markup(text: str, originals: List[str]) -> str:
    """Restore ⟦n⟧ markers to their exact original tokens.

    An out-of-range index is left as-is; it then fails the placeholder guard,
    which is the correct outcome -- the model invented a marker.
    """

    def swap(match: re.Match) -> str:
        idx = int(match.group(1))
        return originals[idx] if 0 <= idx < len(originals) else match.group(0)

    return _MASK_RE.sub(swap, text)


# Sentence segmentation, the last resort before keeping English.
#
# Masking fixed markup fidelity for almost everything, but the longest docs
# paragraphs (370-960 chars, 6-10 tags) still failed: over that much text the
# model reworks clause order and a marker pair ends up dropped or misplaced, so
# the placeholder guard rejects the whole paragraph.  Translating one sentence
# at a time gives the model a short span with two or three markers instead of a
# page with ten, and the results are re-joined with the ORIGINAL separators so
# the reconstruction is exact.
#
# Splits only after . ! ? followed by whitespace and something that starts a new
# sentence (capital, a tag, or a marker).  "license.phone_home_url" and
# "3.11" have no space after the period, so they never split.
# The whitespace run is BOUNDED, not `\s+`.  Unbounded, this is a polynomial
# ReDoS on request-controlled text (CodeQL): for a long run of whitespace whose
# lookahead fails, the engine retries a shrinking `\s+` from every position
# inside the run -- O(n^2) for a payload like ". " + " " * 100000.  Eight covers
# every real sentence separator (" ", "  ", "\n", "\n\n", CRLF); a longer run
# simply is not treated as a sentence boundary, which is harmless because the
# text is re-joined with the ORIGINAL separators either way.
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])(\s{1,8})(?=[A-Z<⟦])")


# Abbreviations whose trailing period is NOT a sentence end.  Without this,
# "Use e.g. Docker." is cut into "Use e.g." + "Docker." and the model is asked
# to translate a two-word fragment with no subject -- grammatical gender and
# verb form then come out wrong in the Romance and Slavic targets.
_ABBREV_END = re.compile(
    r"(?:^|[\s(])(?:e\.g|i\.e|etc|vs|cf|approx|incl|Dr|Mr|Mrs|Ms|St|Fig|No|Inc|Ltd)\.$"
)


def _segments(text: str) -> Tuple[List[str], List[str]]:
    """``(sentences, separators)`` such that re-joining reproduces ``text``."""
    parts = _SENTENCE_SPLIT.split(text)
    segments, separators = parts[0::2], parts[1::2]
    merged_segments: List[str] = []
    merged_separators: List[str] = []
    idx = 0
    while idx < len(segments):
        current = segments[idx]
        # Glue the next sentence back on while this "end" is an abbreviation.
        while idx < len(separators) and _ABBREV_END.search(current):
            current += separators[idx] + segments[idx + 1]
            idx += 1
        merged_segments.append(current)
        if idx < len(separators):
            merged_separators.append(separators[idx])
        idx += 1
    return merged_segments, merged_separators


def _rejoin(segments: List[str], separators: List[str]) -> str:
    """Inverse of :func:`_segments` -- exact, separator-for-separator."""
    out: List[str] = []
    for idx, seg in enumerate(segments):
        out.append(seg)
        if idx < len(separators):
            out.append(separators[idx])
    return "".join(out)
