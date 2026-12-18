#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
SysManage translation service -- GPU/LLM-backed localization for the i18n pass.

A small, self-contained FastAPI service you run on the GPU "beast" box.  It
wraps a local instruction LLM (served by Ollama) behind a simple HTTP API: feed
it English source strings and it returns translations into the 13 non-English
locales SysManage supports.  The per-project backfill clients (docs / backend /
frontend / agent) call this over the LAN to fill in real translations instead of
``[TODO]`` placeholders.

Why an instruction LLM (not a dedicated MT model): UI/doc/log strings are full
of interpolation placeholders (``{{count}}``, ``%s``, ``%(name)s``, ``${VAR}``),
HTML/markup, markdown, file paths, CLI commands and brand names that MUST survive
translation verbatim.  A well-prompted LLM preserves those; classic MT models
mangle them.

Endpoints:
  GET  /health              -- model + Ollama reachability
  GET  /languages           -- the 13 supported target locales
  POST /translate           -- one string  -> {lang: translation, ...}
  POST /translate/batch     -- many strings -> aligned results (THE efficient path)

Run it:
  pip install -r requirements.txt
  # Ollama running + model pulled (see README.md), then:
  TRANSLATION_MODEL=qwen2.5:14b-instruct ./translate_service.py
  # or: uvicorn translate_service:app --host 0.0.0.0 --port 8765

Configuration (env vars):
  OLLAMA_URL          default http://localhost:11434
  TRANSLATION_MODEL   default: AUTO-SELECTED from detected VRAM (CPU model if no
                      GPU).  Set this to pin a specific Ollama tag and skip
                      auto-selection.
  SERVICE_HOST        default 0.0.0.0
  SERVICE_PORT        default 8765
  MAX_BATCH           default 40    (strings per LLM call; chunked above this)
  LANG_CONCURRENCY    default 3     (target languages translated in parallel)
  OLLAMA_TIMEOUT      default 600    (seconds per LLM call)
  NUM_CTX             default 8192  (Ollama context window)
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

# Pure text guards, markup masking and the locale table (translate_guards.py).
from translate_guards import (
    LANGUAGES,
    SERVICE_GUARDS,
    _MASK_RE,
    _PLACEHOLDER_RE,
    _correction_note,
    _language_ok,
    _mask_markup,
    _placeholders_ok,
    _rejoin,
    _segments,
    _strip_surrogates,
    _unmask_markup,
)

# The glossary lives at scripts/i18n_glossary.py -- ONE home, the same
# relative path in all four repos, so `make i18n-strict` imports the very same
# terms this service translates with.  Two copies of a terminology table would
# drift the day someone edited one, and the drift would be invisible: the gate
# would enforce words the translator was never told to use.
#
# sys.path[0] is the CWD for `uvicorn translate_service:app`, not this file's
# directory, so resolve it from __file__.  If it is still missing, log loudly
# and serve WITHOUT the glossary: a translator running degraded beats one that
# will not start.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    # The deterministic checks the verifier and CI run (i18n_quality.py).  The
    # service runs them on its OWN output, so it stops writing half-English
    # values instead of leaving them for a gate to find.
    import i18n_quality
except ImportError:  # pragma: no cover - deployment accident
    i18n_quality = None
try:
    import i18n_glossary as glossary
except ImportError as _exc:  # pragma: no cover - deployment accident
    glossary = None
    print(
        f"WARNING: domain glossary unavailable ({_exc}); translations will "
        "fall back to the everyday sense of product nouns. Expected at "
        "scripts/i18n_glossary.py.",
        file=sys.stderr,
    )

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
SERVICE_HOST = os.getenv("SERVICE_HOST", "0.0.0.0")
SERVICE_PORT = int(os.getenv("SERVICE_PORT", "8765"))
MAX_BATCH = int(os.getenv("MAX_BATCH", "40"))
LANG_CONCURRENCY = int(os.getenv("LANG_CONCURRENCY", "3"))
OLLAMA_TIMEOUT = float(os.getenv("OLLAMA_TIMEOUT", "600"))
NUM_CTX = int(os.getenv("NUM_CTX", "8192"))
# Keep the (single, multilingual) model resident in VRAM between calls so a pass
# never pays an idle-unload reload.  Ollama's default is 5m; "30m" gives slack
# for slow client processing between batches, "-1" pins it forever.  There is no
# per-language model -- switching target language is a prompt change on the same
# resident weights, so this one value covers all 13 languages.
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "30m")


# ---------------------------------------------------------------------------
# Turnkey model selection
# ---------------------------------------------------------------------------
# One multilingual model serves all 13 languages, so the model is a single
# choice sized to the hardware.  By default we DETECT total VRAM and pick the
# largest model that fits with headroom.  Set TRANSLATION_MODEL to pin a
# specific tag and skip all of this.

# WHY AYA AND NOT QWEN (changed 2026-08-14, measured, not assumed).
#
# This ladder used to select qwen2.5, and on a 16 GiB card that meant
# qwen2.5:14b-instruct.  That model BLEEDS ITS DOMINANT LANGUAGE: under a long
# or tag-dense string it drifts back to Chinese mid-sentence.  It had written
# 1,146 corrupted values across the four repos before anything caught it --
# Arabic containing Chinese, Hindi containing Cyrillic ("पлатफ़ोर्म"), Hindi
# containing katakana ("सेटअップ"), one Arabic value carrying the model's own
# commentary ("your answer seems to deviate from the task requirements") as if
# it were prose.  Every guard passed it, because they all asked "is the
# expected script present?" rather than "is an unexpected one present?".
#
# Benchmarked head to head on 20 known-bad strings across ar/hi/ko/zh_TW:
#     qwen2.5:14b-instruct   2 of 8 clean   (75% contaminated)
#     aya-expanse:8b        20 of 20 clean  (0% contaminated)
# and on the full 1,093-string docs re-translation aya was 95% filled with
# zero markup loss.  Aya Expanse is purpose-built multilingual (23 languages)
# and has no Chinese-dominant bias, which is the specific failure here.
#
# ~Q4 footprints: aya 8b≈6, aya 32b≈20 GiB; tiers leave room for KV-cache.
_MODEL_TIERS = [
    (22.0, "aya-expanse:32b"),
    (6.0, "aya-expanse:8b"),
    # Under 6 GiB aya:8b partially offloads to CPU -- slow, but correct.  A
    # smaller qwen would be faster and would quietly corrupt the output again,
    # which is not a trade worth making for a job that runs overnight.
    (0.0, "aya-expanse:8b"),
]
# No GPU: still gives usable translations, just slowly, on CPU.
_CPU_MODEL = "aya-expanse:8b"


def _detect_vram_gib() -> Optional[float]:
    """Largest NVIDIA GPU's TOTAL VRAM in GiB via nvidia-smi, or None (no GPU)."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=10,
            check=True,
        ).stdout.strip()
    except (FileNotFoundError, subprocess.SubprocessError):
        return None
    totals = []
    for line in out.splitlines():
        try:
            totals.append(int(line.strip()) / 1024)
        except ValueError:
            # Non-numeric nvidia-smi output line (header/blank) -- skip it.
            continue
    return max(totals) if totals else None


def _auto_select_model(vram_gib: Optional[float]) -> str:
    if vram_gib is None:
        return _CPU_MODEL
    for floor, model in _MODEL_TIERS:
        if vram_gib >= floor:
            return model
    return _MODEL_TIERS[-1][1]


_VRAM_GIB = _detect_vram_gib()
_MODEL_ENV = os.getenv("TRANSLATION_MODEL")
TRANSLATION_MODEL = _MODEL_ENV or _auto_select_model(_VRAM_GIB)
if _MODEL_ENV:
    MODEL_SOURCE = "TRANSLATION_MODEL override"
elif _VRAM_GIB is not None:
    MODEL_SOURCE = f"auto-selected for {_VRAM_GIB:.1f} GiB VRAM"
else:
    MODEL_SOURCE = "auto-selected for CPU (no GPU detected)"

# A string with no letters at all (pure placeholders / punctuation / numbers /
# code) is returned unchanged -- never worth an LLM round-trip, and translating
# it risks corrupting a ``{{token}}`` or ``%s``.
_HAS_LETTER = re.compile(r"[^\W\d_]", re.UNICODE)

SYSTEM_PROMPT = """You are a professional software-localization engine for the \
SysManage product. You translate UI labels, documentation, log messages and \
error messages from English into {language}.

ABSOLUTE RULES -- follow every one:
1. Preserve, byte-for-byte and in place, anything that is not natural-language \
prose:
   - interpolation placeholders in ANY syntax: {{name}}, {name}, %s, %d, %(x)s, \
{0}, ${VAR}, $VAR, :name, <0>...</0>
   - HTML/XML tags and entities: <code>, <b>, </b>, &mdash;, &amp;, &gt;
   - markdown, URLs, file paths, environment variables, CLI commands and flags, \
and code snippets
2. Do NOT translate product, brand, project, protocol or technology names. Keep \
them exactly: SysManage, OpenBAO, PostgreSQL, SQLite, OpenTelemetry, Grafana, \
Graylog, Prometheus, Ubuntu, Debian, FreeBSD, OpenBSD, NetBSD, Windows, macOS, \
Linux, Docker, Kubernetes, WSL, LXD, KVM, bhyve, JWT, mTLS, TLS, SSH, RBAC, \
SAML, REST, API, CPU, GPU, RAM, UUID.
3. Keep leading/trailing whitespace, capitalization style, and trailing \
punctuation consistent with the source.
4. Translate the meaning naturally and idiomatically for a technical audience -- \
do not translate word-for-word.
5. If a string is only a placeholder/code/symbol with no translatable words, \
return it unchanged.
6. DOMAIN SENSE. Every noun below and throughout this product is a \
SYSTEMS-ADMINISTRATION term. Render it in that sense, never its everyday one: \
a "host" is a managed machine, not a guest; a "job" is scheduled work, not \
employment. Where {language} has an established IT rendering, use it; where it \
has none, KEEP THE ENGLISH TERM rather than invent a literal translation that \
means something else. A fluent translation of the wrong sense is the most \
common failure here and is worse than leaving the English. A further system \
message may define specific terms for this batch; those definitions win.
7. NATIVE NUMBERS AND DATES. Write quantities and measurements the way \
{language} writes them: its digit grouping and decimal separator (e.g. \
German "10.000" and "2,7", French "10 000" and "2,7", Hindi "1,41,424"), and \
its percent style. A date written out in words follows {language}'s \
convention. NEVER change version numbers (Ubuntu 24.04, OAuth 2.0, v1.4.22), \
IP addresses, port numbers, ISO dates (2026-10-05), or any number inside \
code, a path, a command or a placeholder -- those stay exactly as written.

OUTPUT: Return ONLY a JSON object of the exact form \
{"translations": ["...", "..."]} where "translations" is an array with EXACTLY \
the same number of elements as the input array, the i-th element being the \
{language} translation of the i-th input string, in the same order. No prose, \
no markdown fences, no extra keys."""

# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class TranslateRequest(BaseModel):
    text: str = Field(..., description="The English source string.")
    targets: Optional[List[str]] = Field(
        None,
        description="Subset of locale codes to translate into. Defaults to all 13.",
    )
    require_change: bool = Field(
        False,
        description=(
            "Treat output identical to the input as a FAILURE, not a result. "
            "Callers that already filter intentionally-English strings through "
            "their own allow-list know that anything they still send MUST "
            "change; setting this lets the service retry those against the "
            "model instead of returning the English and having it written."
        ),
    )


class BatchTranslateRequest(BaseModel):
    texts: List[str] = Field(..., description="English source strings.")
    targets: Optional[List[str]] = Field(
        None,
        description="Subset of locale codes to translate into. Defaults to all 13.",
    )
    require_change: bool = Field(
        False,
        description=(
            "Treat output identical to the input as a FAILURE, not a result. "
            "Callers that already filter intentionally-English strings through "
            "their own allow-list know that anything they still send MUST "
            "change; setting this lets the service retry those against the "
            "model instead of returning the English and having it written."
        ),
    )


# ---------------------------------------------------------------------------
# Core translation
# ---------------------------------------------------------------------------


def _resolve_targets(targets: Optional[List[str]]) -> List[str]:
    if not targets:
        return list(LANGUAGES.keys())
    unknown = [t for t in targets if t not in LANGUAGES]
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown target locale(s): {unknown}. Supported: {list(LANGUAGES)}",
        )
    return targets


def _chunks(items: List[str], size: int) -> List[List[str]]:
    return [items[i : i + size] for i in range(0, len(items), size)]


# How many CORRECTIVE retries a bad translation gets before the English source
# is kept.  Each one is told what the previous attempt got wrong; two is enough
# because the failure kind usually changes between them (fix the markup, expose
# an untranslated reply) and a third rarely converged in testing.
MAX_CORRECTIONS = 2


def _chunk_payload(
    lang_code: str,
    sources: List[str],
    masked_sources: List[str],
    masks: List[List[str]],
    correction: Optional[str],
) -> dict:
    """The Ollama chat request for one chunk (see :func:`_raw_chunk`)."""
    language = LANGUAGES[lang_code]
    payload = {
        "model": TRANSLATION_MODEL,
        "format": "json",
        "stream": False,
        "keep_alive": OLLAMA_KEEP_ALIVE,
        # num_predict: Ollama shifts the context and keeps generating when a
        # reply never terminates, so without a cap one bad answer runs until
        # the process is restarted (seen 2026-10-08: 14,000+ tokens, GPU held,
        # every later request queued behind it).  No real reply needs more
        # tokens than the context window holds.
        "options": {"temperature": 0, "num_ctx": NUM_CTX, "num_predict": NUM_CTX},
        "messages": [
            {
                "role": "system",
                "content": SYSTEM_PROMPT.replace("{language}", language),
            },
            {
                "role": "user",
                "content": json.dumps(masked_sources, ensure_ascii=False),
            },
        ],
    }
    # Define only the domain terms this batch actually uses.  The dictionary
    # spans all four repositories and would swamp the payload if sent whole;
    # filtered, a small batch carries a handful of definitions.  Computed from
    # the UNMASKED sources so that words inside markup still match.
    gloss = (
        glossary.render(
            glossary.relevant(sources),
            language,
            lang_code,
            glossary.protected(sources),
        )
        if glossary is not None
        else ""
    )
    if gloss:
        payload["messages"].insert(1, {"role": "system", "content": gloss})
    if any(masks):
        payload["messages"].insert(
            1,
            {
                "role": "system",
                "content": (
                    "Some inputs contain markers of the form ⟦0⟧, ⟦1⟧, ⟦2⟧ … "
                    "Each stands for a piece of markup or an interpolation "
                    "placeholder that has been removed. Copy every marker into "
                    "your translation EXACTLY as written, keeping the same "
                    "number of them, and place each one where the corresponding "
                    "content belongs in the target language. Never translate, "
                    "renumber, merge, drop or invent a marker."
                ),
            },
        )
    if correction:
        payload["messages"].insert(1, {"role": "system", "content": correction})
    return payload


async def _chunk_call(
    client: httpx.AsyncClient,
    sources: List[str],
    masks: List[List[str]],
    payload: dict,
) -> Optional[List[str]]:
    """POST one chunk; the restored, aligned translations, or None to retry."""
    try:
        # OLLAMA_URL is operator config (env/default localhost), NOT request
        # input -- not attacker-controllable, so this is not SSRF.
        resp = await client.post(  # nosemgrep: tainted-fastapi-http-request-httpx
            f"{OLLAMA_URL}/api/chat", json=payload, timeout=OLLAMA_TIMEOUT
        )
        resp.raise_for_status()
        content = resp.json()["message"]["content"]
        parsed = json.loads(content)
        out = parsed["translations"] if isinstance(parsed, dict) else parsed
        if isinstance(out, list) and len(out) == len(sources):
            # Restore the masked markup, then strip lone surrogates the model may
            # emit -- they'd be valid here but crash JSON serialization of the
            # HTTP response.
            restored = [
                _strip_surrogates(_unmask_markup(str(x), originals))
                for x, originals in zip(out, masks)
            ]
            if await aligned(
                client, OLLAMA_URL, OLLAMA_KEEP_ALIVE, OLLAMA_TIMEOUT, sources, restored
            ):
                return restored
            # Right count, wrong order: fall through to one-at-a-time.
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        # Transport/parse error or shape mismatch: fall through to the
        # caller's one-at-a-time retry rather than failing the whole chunk.
        pass
    return None


async def _raw_chunk(
    client: httpx.AsyncClient,
    lang_code: str,
    sources: List[str],
    correction: Optional[str] = None,
    mask: bool = True,
) -> List[str]:
    """One Ollama call for a chunk -> length-aligned translations.

    Placeholders and markup are masked out before the call and restored after,
    so the model never has to reproduce a tag.  On any failure or length
    mismatch the items are retried one-at-a-time, and anything still failing
    falls back to the English source, so the result is always complete and
    aligned (never a crash mid-pass).  Placeholder integrity is enforced by
    ``_ollama_translate_chunk`` on top of this.

    ``mask=False`` sends the markup as written, for the strings whose markers
    the model drops (see :func:`_unmasked_attempt`).
    """
    masked_sources: List[str] = []
    masks: List[List[str]] = []
    for src in sources:
        masked, originals = _mask_markup(src) if mask else (src, [])
        masked_sources.append(masked)
        masks.append(originals)
    payload = _chunk_payload(lang_code, sources, masked_sources, masks, correction)
    restored = await _chunk_call(client, sources, masks, payload)
    if restored is not None:
        return restored

    # Length mismatch or error: retry one-at-a-time so a single bad string
    # can't poison the whole chunk.  If even that fails, keep the English.
    if len(sources) > 1:
        results: List[str] = []
        for s in sources:
            single = await _raw_chunk(client, lang_code, [s], correction, mask)
            results.append(single[0])
        return results
    return list(sources)  # give back the English source as a last resort


async def _unmasked_attempt(
    client: httpx.AsyncClient,
    lang_code: str,
    src: str,
    why_bad: Callable[[str, str], Optional[str]],
) -> Tuple[str, Optional[str]]:
    """Translate ``src`` with its markup left in place: ``(text, reason)``.

    Masking is what lets the model carry long, tag-dense paragraphs, but it
    has its own failure: aya drops the markers around an inline phrase it
    reorders (``A ⟦0⟧Red Hat Satellite alternative⟦1⟧ ...`` came back with
    no markers at all), even in a one-line sentence, and the corrections
    cannot fix that -- measured 2026-11-06, when ~6,000 docs strings sat at
    "fallback:placeholders" run after run.  Shown the real tags, the same
    model keeps them, because ``<strong>`` means something and ``⟦0⟧`` does
    not.  One correction follows a failed first try.  ``reason`` is None
    when the text passed every guard.
    """
    note: Optional[str] = None
    cand, reason = src, "placeholders"
    for _ in range(2):
        out = await _raw_chunk(client, lang_code, [src], correction=note, mask=False)
        cand = out[0] if out else src
        reason = why_bad(src, cand)
        if reason is None:
            break
        note = _correction_note(reason, src, lang_code)
    return cand, reason


def _why_bad(lang_code: str, require_change: bool, src: str, txt: str) -> Optional[str]:
    """Why ``txt`` is not an acceptable translation of ``src``, or None.

    The guards of :func:`_ollama_translate_chunk`, in the order they apply.
    """
    if _MASK_RE.search(txt):
        # A mask marker survived restoration, so the model invented one
        # (an index we never issued) or mangled its digits.  Unmasking
        # leaves those literal, and _placeholders_ok would NOT catch it --
        # ⟦9⟧ is not a placeholder -- so a stray marker would land in the
        # locale file and render to users verbatim.
        return "markers"
    if not _placeholders_ok(src, txt):
        return "placeholders"
    if txt.count("`") > src.count("`"):
        # Markdown code quotes the model added around a tag (`<code>x</code>`,
        # seen 2026-11-06 once real tags were shown): every guard passes them
        # and the page renders the backticks.
        return "shape"
    if not _language_ok(lang_code, txt):
        return "language"
    why = i18n_quality.problem(lang_code, src, txt) if i18n_quality else None
    if why and why.startswith("untranslated English"):
        # English left in the answer, whole or word by word ("Cliquer
        # 'Ajouter Dépôt' to appliquer to tous compatible hôtes").  The
        # script guard above cannot see it: it is the right alphabet.
        return "english"
    if why and not why.startswith("placeholders"):
        # Not a translation at all: an "[English, translation]" PAIR (the
        # model did this for 95 nl/ru values on 2026-10-10 and they were
        # saved as Python list text), a pipeline marker, or an en/em
        # dash.  Placeholders are judged by _placeholders_ok above.
        return "shape"
    if require_change and txt.strip() == src.strip():
        # The caller filters its intentionally-English strings out before
        # sending, so anything that arrives here MUST change.  Without this
        # the language guard passes an all-Latin reply (it cannot tell a
        # product name from the model giving up), the client writes the
        # English, and the string is silently never translated.
        return "untranslated"
    return None


async def _corrected(
    client: httpx.AsyncClient,
    lang_code: str,
    src: str,
    reason: str,
    why_bad: Callable[[str, str], Optional[str]],
) -> Tuple[str, Optional[str]]:
    """Retry ``src`` alone with corrections: ``(text, reason)``.

    Retry this one string alone, HERE on the GPU box.  Doing it here
    rather than letting the caller re-POST is the whole point: the
    client cannot tell "the model legitimately kept this as-is" from
    "we gave up and returned the English", so it used to re-send over
    the network and guess -- which looped forever on strings whose
    correct answer IS the English.

    The retry carries a CORRECTION naming the specific failure.  Sampling
    is temperature 0, so an identical prompt returns an identical answer:
    the old blind retry could not possibly succeed where the first call
    failed, which is why markup-heavy docs strings sat at
    "fallback:placeholders" run after run.
    Up to MAX_CORRECTIONS attempts, each told what the LAST one got wrong.
    A second pass is worth it because the failures change kind: fixing the
    markup often exposes an untranslated reply, and vice versa.
    """
    cand: str = src
    for _ in range(MAX_CORRECTIONS):
        note = _correction_note(reason, src, lang_code)
        retry = await _raw_chunk(client, lang_code, [src], correction=note)
        cand = retry[0] if retry else src
        reason = why_bad(src, cand)
        if reason is None:
            break
    if reason in ("placeholders", "markers") and _PLACEHOLDER_RE.search(src):
        cand, reason = await _unmasked_attempt(client, lang_code, src, why_bad)
    return cand, reason


async def _segmented(
    client: httpx.AsyncClient,
    lang_code: str,
    src: str,
    why_bad: Callable[[str, str], Optional[str]],
) -> Optional[str]:
    """Translate ``src`` sentence by sentence; the re-joined text, or None.

    Last resort: a long paragraph the model cannot carry markers across in
    one piece is usually fine in three-sentence bites.
    """
    segments, separators = _segments(src)
    if len(segments) <= 1:
        return None
    translated = await _raw_chunk(client, lang_code, segments)
    stitched = _rejoin(translated, separators)
    # _raw_chunk falls back to English PER SEGMENT, so a paragraph can
    # come back with one untranslated sentence embedded in it.  The
    # stitched result would then differ from the English source, so
    # neither the require_change check here nor the strict gate
    # downstream would notice -- a silent half-translation.  Demand that
    # every segment carrying letters actually moved.
    stalled = [
        seg
        for seg, out in zip(segments, translated)
        if _HAS_LETTER.search(seg) and out.strip() == seg.strip()
    ]
    if not stalled and why_bad(src, stitched) is None:
        return stitched
    return None


async def _repair(
    client: httpx.AsyncClient,
    lang_code: str,
    src: str,
    reason: str,
    why_bad: Callable[[str, str], Optional[str]],
) -> Tuple[str, str]:
    """``(text, status)`` for a string whose first translation was bad."""
    cand, why = await _corrected(client, lang_code, src, reason, why_bad)
    if why is None:
        return cand, "ok"
    stitched = await _segmented(client, lang_code, src, why_bad)
    if stitched is not None:
        # Plain "ok", NOT "ok:segmented": every client tests
        # ``status == "ok"`` exactly, so a decorated success value would
        # be read as a failure and this translation thrown away.
        return stitched, "ok"
    return src, f"fallback:{why}"


async def _ollama_translate_chunk(
    client: httpx.AsyncClient,
    lang_code: str,
    sources: List[str],
    require_change: bool = False,
) -> List[Tuple[str, str]]:
    """Translate a chunk AND guarantee placeholder + language integrity.

    A translation that mangled its placeholders, or came back in the wrong
    language entirely, is retried once on its own; if it is still bad the
    English source is kept.  Returning English is the right failure mode for
    both: a later pass can retry it, and the strict gate reports it -- whereas
    shipping a placeholder-corrupted string breaks interpolation at runtime,
    and shipping Korean text to Arabic users is worse than shipping English.
    """
    why_bad = functools.partial(_why_bad, lang_code, require_change)
    out = await _raw_chunk(client, lang_code, sources)
    repaired: List[Tuple[str, str]] = []
    for src, txt in zip(sources, out):
        reason = why_bad(src, txt)
        if reason is None:
            repaired.append((txt, "ok"))
            continue
        repaired.append(await _repair(client, lang_code, src, reason, why_bad))
    return repaired


async def _translate_one_language(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    lang_code: str,
    translatable: List[str],
    require_change: bool = False,
) -> List[Tuple[str, str]]:
    async with sem:
        out: List[Tuple[str, str]] = []
        for chunk in _chunks(translatable, MAX_BATCH):
            out.extend(
                await _ollama_translate_chunk(client, lang_code, chunk, require_change)
            )
        return out


async def _translate(
    texts: List[str], targets: List[str], require_change: bool = False
) -> Tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    """Translate ``texts`` into every code in ``targets``.

    Returns ``(translations, statuses)`` -- one dict per input string each.
    ``statuses[i][lang]`` is ``"ok"`` or ``"fallback:<reason>"``, so the client
    never has to infer failure from "the output equals the input".
    Pure-placeholder/empty strings are passed through unchanged for every
    language without hitting the model.
    """
    # Split into the indices that actually need translating vs. pass-throughs.
    needs_idx = [i for i, t in enumerate(texts) if _HAS_LETTER.search(t)]
    translatable = [texts[i] for i in needs_idx]

    per_lang: Dict[str, List[str]] = {}
    if translatable:
        sem = asyncio.Semaphore(LANG_CONCURRENCY)
        async with httpx.AsyncClient() as client:
            tasks = {
                code: _translate_one_language(
                    client, sem, code, translatable, require_change
                )
                for code in targets
            }
            done = await asyncio.gather(*tasks.values())
        per_lang = dict(zip(tasks.keys(), done))

    # Reassemble aligned to the original input order, restoring pass-throughs.
    results: List[Dict[str, str]] = []
    statuses: List[Dict[str, str]] = []
    back = {orig_i: j for j, orig_i in enumerate(needs_idx)}
    for i, src in enumerate(texts):
        row: Dict[str, str] = {}
        srow: Dict[str, str] = {}
        for code in targets:
            if i in back:
                row[code], srow[code] = per_lang[code][back[i]]
            else:
                # Pure placeholder/empty: never sent to the model, and the
                # source IS the correct output -- report it as ok so the client
                # writes it instead of treating "unchanged" as a failure.
                row[code], srow[code] = src, "ok"
        results.append(row)
        statuses.append(srow)
    return results, statuses


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


def _gpu_info() -> List[str]:
    """Best-effort GPU/VRAM lines via nvidia-smi (no torch/CUDA dependency)."""
    try:
        proc = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=index,name,memory.total,memory.free",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return ["GPU        : none detected via nvidia-smi (CPU or non-NVIDIA)"]
    if proc.returncode != 0:
        # nvidia-smi exists but failed. The common cause on a box that DOES have
        # a GPU is a driver/library version mismatch after an unrebooted driver
        # update -- name it explicitly with the fix, since the generic "no GPU"
        # line sent the operator on a hunt last time.
        err = (proc.stderr or proc.stdout or "").strip().splitlines()
        detail = err[0] if err else f"nvidia-smi exited {proc.returncode}"
        out_lines = [f"GPU        : nvidia-smi FAILED -- {detail}"]
        low = detail.lower()
        if "mismatch" in low or "nvml" in low or "failed to initialize" in low:
            out_lines.append(
                "             -> NVIDIA driver/library version mismatch: REBOOT "
                "this box (or reload the nvidia kernel modules) to fix"
            )
        return out_lines
    out = proc.stdout.strip()
    lines: List[str] = []
    for row in out.splitlines():
        parts = [c.strip() for c in row.split(",")]
        if len(parts) != 4:
            continue
        idx, name, total_mib, free_mib = parts
        try:
            total_gib = int(total_mib) / 1024
            free_gib = int(free_mib) / 1024
            lines.append(
                f"GPU {idx}      : {name} -- {total_gib:.1f} GiB total, "
                f"{free_gib:.1f} GiB free"
            )
        except ValueError:
            lines.append(f"GPU {idx}      : {name} -- {total_mib} MiB total")
    return lines or ["GPU        : nvidia-smi reported no devices"]


def _remediation_lines() -> List[str]:
    """Operator hint lines when we're on the CPU fallback model (no GPU seen).

    The CPU-tier model translates poorly enough that it often echoes the source
    (which silently fails the downstream ``translate-check`` gate), so surface
    the exact recovery commands right in the service's own output instead of
    making the operator reverse-engineer it from a failed ``make lint``.
    """
    largest = _MODEL_TIERS[2][1]  # qwen2.5:14b-instruct -- the usual GPU pick
    return [
        "no GPU detected -> using the CPU model, which may ECHO the source",
        "  to recover if this box HAS a GPU:",
        "    1. nvidia-smi                     # confirm the GPU is visible",
        "    2. ollama ps                      # is a model stuck loaded on CPU?",
        f"    3. ollama stop {TRANSLATION_MODEL}   # unload it "
        "(or: sudo systemctl restart ollama)",
        "    4. restart this service           # re-detects VRAM, picks the GPU model",
        f"  or force a specific pulled model:  TRANSLATION_MODEL={largest} "
        "python3 ./translate_service.py",
    ]


def _print_startup_banner() -> None:
    print("=" * 64, flush=True)
    print("SysManage translation service", flush=True)
    print(f"  model      : {TRANSLATION_MODEL}  [{MODEL_SOURCE}]", flush=True)
    print(f"  ollama     : {OLLAMA_URL}  (keep_alive={OLLAMA_KEEP_ALIVE})", flush=True)
    print(f"  listening  : {SERVICE_HOST}:{SERVICE_PORT}", flush=True)
    for line in _gpu_info():
        print(f"  {line}", flush=True)
    if _VRAM_GIB is None and not _MODEL_ENV:
        for line in _remediation_lines():
            print(f"  {line}", flush=True)
    print("=" * 64, flush=True)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Printed on startup whether launched via __main__ or `uvicorn translate_service:app`.
    _print_startup_banner()
    # Turnkey nudge: since the model is auto-chosen, tell the operator if it
    # still needs pulling (Ollama does not auto-pull on first request).
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(f"{OLLAMA_URL}/api/tags", timeout=10)
            r.raise_for_status()
            names = [m["name"] for m in r.json().get("models", [])]
        base = TRANSLATION_MODEL.split(":")[0]
        if any(n == TRANSLATION_MODEL or n.split(":")[0] == base for n in names):
            print(f"  ollama     : model '{TRANSLATION_MODEL}' present ✓", flush=True)
        else:
            print(
                f"  ollama     : '{TRANSLATION_MODEL}' NOT pulled -- run:  "
                f"ollama pull {TRANSLATION_MODEL}",
                flush=True,
            )
    except httpx.HTTPError:
        print(
            f"  ollama     : could not reach {OLLAMA_URL} to verify the model",
            flush=True,
        )
    print("=" * 64, flush=True)
    yield


app = FastAPI(
    title="SysManage Translation Service",
    description="LLM-backed English->13-locale translation for the i18n pass.",
    version="1.0.0",
    lifespan=lifespan,
)


# Verification (POST /verify/batch) lives in translate_verify.py; it shares
# this service's Ollama, model and markup masking.
from translate_verify import VERIFIER_VERSION, aligned, make_router  # noqa: E402

app.include_router(
    make_router(
        OLLAMA_URL,
        os.getenv("VERIFY_JUDGE_MODEL", TRANSLATION_MODEL),
        LANGUAGES,
        _mask_markup,
        OLLAMA_TIMEOUT,
        OLLAMA_KEEP_ALIVE,
    )
)


# nosemgrep: sysmanage-route-without-auth -- dev tool on the translation box, never shipped
@app.get("/languages")
async def languages() -> dict:
    return {"languages": LANGUAGES, "count": len(LANGUAGES)}


# nosemgrep: sysmanage-route-without-auth -- dev tool on the translation box, never shipped
@app.get("/health")
async def health() -> dict:
    ollama_ok = False
    models: List[str] = []
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(f"{OLLAMA_URL}/api/tags", timeout=10)
            r.raise_for_status()
            models = [m["name"] for m in r.json().get("models", [])]
            ollama_ok = True
    except httpx.HTTPError:
        # Ollama unreachable for the tags probe -- report it as not-ready in the
        # health payload rather than raising.
        pass
    model_pulled = any(
        m == TRANSLATION_MODEL or m.split(":")[0] == TRANSLATION_MODEL.split(":")[0]
        for m in models
    )
    return {
        "status": "ok" if (ollama_ok and model_pulled) else "degraded",
        "ollama_url": OLLAMA_URL,
        "ollama_reachable": ollama_ok,
        "model": TRANSLATION_MODEL,
        "model_source": MODEL_SOURCE,
        "model_pulled": model_pulled,
        "available_models": models,
        "target_languages": list(LANGUAGES.keys()),
        # Which output guards this build enforces.  Deployment is a manual scp
        # to the GPU box, so without this there is no way to tell a restarted
        # service from one still running the previous file -- and the guards are
        # invisible when working (they only ever suppress bad output).
        "guards": sorted(SERVICE_GUARDS),
        "verifier": VERIFIER_VERSION,
    }


# nosemgrep: sysmanage-route-without-auth -- dev tool on the translation box, never shipped
@app.post("/translate")
async def translate(req: TranslateRequest) -> dict:
    targets = _resolve_targets(req.targets)
    rows, statuses = await _translate([req.text], targets, req.require_change)
    return {"source": req.text, "translations": rows[0], "status": statuses[0]}


# nosemgrep: sysmanage-route-without-auth -- dev tool on the translation box, never shipped
@app.post("/translate/batch")
async def translate_batch(req: BatchTranslateRequest) -> dict:
    if not req.texts:
        return {"count": 0, "targets": _resolve_targets(req.targets), "results": []}
    targets = _resolve_targets(req.targets)
    rows, statuses = await _translate(req.texts, targets, req.require_change)
    return {
        "count": len(req.texts),
        "targets": targets,
        # ``status`` is per-language, alongside ``translations``: "ok" or
        # "fallback:<reason>".  Clients MUST branch on it rather than compare
        # the output to the input -- comparing is what made strings whose
        # correct translation IS the English retry forever.
        "results": [
            {"source": src, "translations": row, "status": st}
            for src, row, st in zip(req.texts, rows, statuses)
        ],
    }


def main() -> None:
    import uvicorn

    # The model + GPU/VRAM banner is printed by the lifespan handler, so it
    # shows whether launched here or via `uvicorn translate_service:app`.
    uvicorn.run(app, host=SERVICE_HOST, port=SERVICE_PORT, log_level="info")


if __name__ == "__main__":
    main()
