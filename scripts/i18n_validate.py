#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""i18n extraction + validation pipeline for sysmanage frontend.

Modes (one required):
  --extract  Scan ``frontend/src/`` for ``t('key', 'English fallback')`` calls
             and emit a flat JSON of {key: en_fallback} to stdout.
  --validate Verify every key referenced in code exists in every locale
             JSON.  Exit non-zero on missing keys.  Lists orphaned
             (in-locale-but-not-in-code) keys as a warning.
  --seed     Like ``--validate`` but in seed mode: missing keys in
             non-English locales are filled with the English fallback
             prefixed by ``[TODO] ``, so a reviewer can grep and complete.
             Exits 0 even when seeding occurred.

Common to all three: walks the locale tree at
``frontend/public/locales/<lang>/translation.json``.

Run from the repo root.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "frontend" / "src"
LOCALES_DIR = REPO_ROOT / "frontend" / "public" / "locales"

# Prefixes used in template-literal ``t(`prefix.${var}`)`` lookups -- the
# regex extractor sees only the static prefix, so any nested key under one
# of these is "live" even if no static reference matches it.  Keep this
# list in sync with grep:
#   grep -ohE "t\(\`[a-zA-Z][a-zA-Z0-9._]*\.\\\${" frontend/src/**/*.tsx
DYNAMIC_KEY_PREFIXES = (
    "airgap.freshness.label.",  # Phase 11 B4 -- t(`airgap.freshness.label.${label}`)
    "engine.",  # Phase 11 B7 -- engine plan-description envelope: t(cmd.description_key, params)
    "hostDetail.hypervisor.state.",
    # Phase 12.5 -- the Windows edition picker maps over WINDOWS_EDITIONS and
    # calls t(edition.labelKey, edition.label), so the keys never appear as
    # literals.  The list is the engine's own edition keys; see
    # hostDetailTypes.WINDOWS_EDITIONS.
    "hostDetail.windowsEdition",
    "maintenanceWindows.day.",  # Phase 14.2 -- t(`maintenanceWindows.day.${d}`)
    "maintenanceWindows.state.",  # Phase 14.2 -- t(`maintenanceWindows.state.${status.state}`)
    "nav.role.",  # Phase 11 -- role chip uses t(`nav.role.${serverRole}`)
    # Not read by t() at all: scripts/render_pq_browser_pages.py renders these
    # into the static frontend/public/pq-browser/<lang>.html pages that nginx
    # serves to a browser using classical key exchange.  Stripping them would
    # delete the text of those pages.
    "postQuantum.browserPage.",
    # Phase 21.1 S4 -- the run-status chip uses
    # t(`queryPacks.runStatus.${run.status}`).  NOT strippable: these four are
    # live translations the scanner cannot see, and "partial" in particular
    # carries the distinction the whole phase exists for -- a host that could
    # not answer is not a host that answered "nothing".
    "queryPacks.runStatus.",
    # Phase 21.1 S5 -- the live-query chips use
    # t(`queryPacks.liveStatus.${live.status}`) and
    # t(`queryPacks.targetStatus.${target.status}`). Same reason as
    # runStatus above: dynamic keys are invisible to the scanner, and
    # stripping them would delete live translations.
    "queryPacks.liveStatus.",
    "queryPacks.targetStatus.",
    "scripts.status.",
    # Security role and group names come from the database in English;
    # roleLabel()/roleGroupLabel() look them up as
    # t(`securityRoles.role.${slug}`) / t(`securityRoles.group.${slug}`).
    "securityRoles.group.",
    "securityRoles.role.",
    "secrets.api_provider.",
    "secrets.certificate_type.",
    "secrets.cert_type.",
    "secrets.database_engine.",
    "secrets.key_type.",
    "secrets.type.",
)

# Match a JS string literal: ``"..."`` or ``'...'`` with backslash
# escapes.  Crucially, the OPPOSITE quote character is freely allowed
# inside -- so the earlier ``[^'"\\]`` shape was wrong because it
# rejected apostrophes inside ``"don't"``.  Build the two forms
# separately and union them.
_DOUBLE_QUOTED = r'"(?:[^"\\]|\\.)*"'
_SINGLE_QUOTED = r"'(?:[^'\\]|\\.)*'"
_STRING_LITERAL = rf"(?:{_DOUBLE_QUOTED}|{_SINGLE_QUOTED})"
# Fallbacks are sometimes split with JS string concatenation
# (``"long line one " + "long line two"``) to keep individual literals
# under the line-length cap.  Match one or more literals joined by ``+``.
_CONCAT_STRING = rf"{_STRING_LITERAL}(?:\s*\+\s*{_STRING_LITERAL})*"

# Match ``t('key.path' [, 'English fallback'])`` -- the fallback is
# optional because Pro+ tends to call ``t('login.title')`` without one
# (relying on en/ as the source of truth) while OSS calls
# ``t('mirror.add', 'Add Mirror')`` with the en value inline.  Both forms
# are valid; we extract the key in either case and capture the fallback
# only when present.  Ignores ``t(`template`)`` template literals -- those
# need DYNAMIC_KEY_PREFIXES coverage instead.
T_CALL_WITH_FALLBACK = re.compile(
    rf"""\bt\(\s*['"]([\w.-]+)['"]\s*,\s*({_CONCAT_STRING})\s*[,)]""",
    re.MULTILINE,
)
# Keys handed to ``t()`` INDIRECTLY, through an object literal:
#
#     const CATEGORY_META = { fleet: { key: 'nav.cat.fleet', def: 'Fleet' } };
#     ...  t(CATEGORY_META[id].key, CATEGORY_META[id].def)
#
# The call site has no string literal, so every matcher above misses it and the
# key reads as an orphan -- or, far worse, is simply absent from every locale
# and silently renders its English default in all 14 languages.  That is
# exactly what happened to the whole top-level navigation, the Settings
# categories, the host-detail tab categories and the command palette: 44 keys,
# permanently English, with every gate green.
#
# Matching the DECLARATION rather than the call site catches the whole family
# and, more importantly, catches the next one automatically.  The value must be
# dotted and lower-camel to keep this from matching React's `key=` prop or an
# arbitrary `key: 'some-id'`.
KEY_PROP_REFERENCE = re.compile(
    r"""\b(?:labelKey|helpKey|translationKey|tabKey|key)\s*:\s*"""
    r"""['"]([a-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+)['"]""",
)

# The English value usually sits right next to it under a predictable name, so
# the seeder can populate en.json instead of leaving a blank.
KEY_PROP_WITH_DEFAULT = re.compile(
    r"""\b(?:labelKey|helpKey|translationKey|tabKey|key)\s*:\s*"""
    r"""['"]([a-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+)['"]\s*,\s*"""
    r"""(?:def|label|labelDefault|labelFallback|helpFallback|fallback)\s*:\s*"""
    rf"""({_STRING_LITERAL})""",
    re.MULTILINE,
)

# Permissive reference-only matcher: catches the key from any ``t('key',
# …)`` or ``t('key')`` call regardless of what the second argument looks
# like.  Used to mark keys as "referenced" even when the strict fallback
# regex can't parse the fallback expression (e.g., function-call
# fallbacks, complex template literals).  Note: ``[,)]`` here covers both
# one-arg and two-arg call shapes.
T_CALL_KEY_ONLY = re.compile(
    r"""\bt\(\s*['"]([\w.-]+)['"]\s*[,)]""",
    re.MULTILINE,
)

# Match a static template literal: backtick-delimited string with no
# ``${...}`` interpolation.  These behave like ordinary string fallbacks
# (e.g., ``t('key', `Some text`)``) and can be safely captured.
_PLAIN_TEMPLATE = r"`(?:[^`\\$]|\\.|\$(?!\{))*`"

# Match ``t('key', `static template`)`` for static template fallbacks.
T_CALL_TEMPLATE_FALLBACK = re.compile(
    rf"""\bt\(\s*['"]([\w.-]+)['"]\s*,\s*({_PLAIN_TEMPLATE})\s*[,)]""",
    re.MULTILINE,
)

# Match ``t('key', String.raw`static text`)``: a raw template keeps every
# backslash as written (Windows paths such as ``C:\ProgramData``), so its
# runtime value is the text between the backticks, unescaped.  Sonar asks for
# String.raw over doubled backslashes; without this matcher the key had no
# English default for the seeder.  Interpolated raw templates are not matched.
_RAW_TEMPLATE = r"String\.raw`(?:[^`$]|\$(?!\{))*`"
T_CALL_RAW_TEMPLATE_FALLBACK = re.compile(
    rf"""\bt\(\s*['"]([\w.-]+)['"]\s*,\s*({_RAW_TEMPLATE})\s*[,)]""",
    re.MULTILINE,
)

# Match any template literal (with or without ``${...}`` interpolation)
# as a fallback.  Static text is extracted; ``${expr}`` segments are
# replaced with ``{{}}`` placeholders so the JSON value remains
# user-readable instead of containing raw JS expressions.  Used as a
# fallback when ``T_CALL_TEMPLATE_FALLBACK`` doesn't match.
_ANY_TEMPLATE = r"`(?:[^`\\]|\\.|\$\{[^}]*\})*`"
T_CALL_INTERP_TEMPLATE_FALLBACK = re.compile(
    rf"""\bt\(\s*['"]([\w.-]+)['"]\s*,\s*({_ANY_TEMPLATE})\s*[,)]""",
    re.MULTILINE,
)
_INTERP_EXPR = re.compile(r"\$\{[^}]*\}")

# Match ``t('key', { defaultValue: 'fallback', ...other options })`` -- a
# common i18next idiom when the call also passes interpolation params.
# Restricted to single-line object literals to avoid back-tracking
# explosions; multi-line cases would need a real JS parser.
T_CALL_DEFAULTVALUE = re.compile(
    rf"""\bt\(\s*['"]([\w.-]+)['"]\s*,\s*\{{[^{{}}\n]*?defaultValue\s*:\s*({_STRING_LITERAL})""",
    re.MULTILINE,
)


def _decode_string_literal(literal: str) -> str:
    """Decode a single JS string literal (with surrounding quotes) into
    its runtime value.  Handles the common escapes (``\\n``, ``\\t``,
    quote-self, backslash-self)."""
    quote = literal[0]
    inner = literal[1:-1]
    # Order matters: unescape backslash last so we don't double-process
    # already-decoded escapes.
    inner = inner.replace(f"\\{quote}", quote)
    inner = inner.replace("\\n", "\n").replace("\\t", "\t")
    inner = inner.replace("\\\\", "\\")
    return inner


_STRING_LITERAL_RE = re.compile(_STRING_LITERAL)


def _decode_fallback(expr: str) -> str:
    """Decode a fallback expression (one literal or several joined by
    ``+``) into the final English string."""
    return "".join(
        _decode_string_literal(m.group(0)) for m in _STRING_LITERAL_RE.finditer(expr)
    )


def extract_keys() -> dict[str, str]:
    """Walk ``frontend/src/`` and return {key: english_fallback}."""
    keys: dict[str, str] = {}
    for pattern in ("*.tsx", "*.ts"):
        for path in SRC_DIR.rglob(pattern):
            if not _is_test_file(path):
                keys.update(_extract_from_file(path))
    return keys


def _is_test_file(path: Path) -> bool:
    """Tests call ``t()`` with made-up keys (``greeting``, ``pluginOnlyKey``).

    Walking them seeded those keys into the shipped catalogs as
    ``[MISSING:greeting]`` -- four of them sat in en/translation.json until a
    2026-10-07 audit.  Only application code defines the catalog.
    """
    return "__tests__" in path.parts or ".test." in path.name or ".spec." in path.name


def _fill_unset(found: dict[str, str], matches, value_of) -> None:
    """Set ``found[key] = value_of(match)`` for each match whose key has no
    non-empty value yet (an earlier, stronger form wins)."""
    for match in matches:
        key = match.group(1)
        if key in found and found[key]:
            continue
        found[key] = value_of(match)


def _extract_from_file(path: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return found
    # Two-arg form first -- the fallback expression is the en authoritative
    # value.  The expression may be one literal, several literals joined
    # by ``+``, or contain the opposite quote character internally; the
    # decoder handles all three shapes.
    for match in T_CALL_WITH_FALLBACK.finditer(text):
        key, fallback_expr = match.group(1), match.group(2)
        fallback = _decode_fallback(fallback_expr)
        if key in found and found[key] != fallback:
            continue  # first writer wins on conflict
        found[key] = fallback
    # Static template-literal form: ``t('key', `Some text`)``.  Treated
    # identically to a plain string fallback once the backticks are
    # stripped.  Skipped silently for interpolated templates.
    _fill_unset(
        found,
        T_CALL_TEMPLATE_FALLBACK.finditer(text),
        lambda match: match.group(2)[1:-1],  # strip surrounding backticks
    )
    # ``t('key', String.raw`C:\path`)``: the raw text, backslashes kept.
    _fill_unset(
        found,
        T_CALL_RAW_TEMPLATE_FALLBACK.finditer(text),
        lambda match: match.group(2)[len("String.raw`") : -1],
    )
    # ``defaultValue:`` option form: ``t('key', { defaultValue: '...' })``
    # -- common when the call also passes interpolation params.
    _fill_unset(
        found,
        T_CALL_DEFAULTVALUE.finditer(text),
        lambda match: _decode_string_literal(match.group(2)),
    )
    # Interpolated template-literal fallback -- last-resort extraction so
    # ``t('key', `Hello ${name}`)`` doesn't end up with no fallback at
    # all.  ``${expr}`` is rewritten to ``{{}}`` so the resulting string
    # is human-readable (and i18next-compatible enough that calling
    # interpolation with the right options would still work).
    _fill_unset(
        found,
        T_CALL_INTERP_TEMPLATE_FALLBACK.finditer(text),
        # strip surrounding backticks, then rewrite each ``${expr}``
        lambda match: _INTERP_EXPR.sub("{{}}", match.group(2)[1:-1]),
    )
    # Permissive reference matcher for keys whose fallback expression the
    # strict regex couldn't capture (e.g., function-call fallbacks).  We
    # don't know the en value from source, so the seeder will leave an
    # empty placeholder when populating en.
    for match in T_CALL_KEY_ONLY.finditer(text):
        key = match.group(1)
        found.setdefault(key, "")
    # Indirect references via an object literal (see KEY_PROP_REFERENCE).
    for match in KEY_PROP_WITH_DEFAULT.finditer(text):
        found.setdefault(match.group(1), match.group(2)[1:-1])
    for match in KEY_PROP_REFERENCE.finditer(text):
        found.setdefault(match.group(1), "")
    return found


def flatten(d: dict, prefix: str = "") -> dict[str, str]:
    """Flatten a nested locale JSON into {dotted.key: leaf_value}."""
    out: dict[str, str] = {}
    for key, value in d.items():
        joined = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            out.update(flatten(value, joined))
        else:
            out[joined] = value
    return out


def insert_dotted(target: dict, dotted_key: str, value) -> None:
    """Insert ``value`` at ``dotted_key`` in ``target``.

    If a non-dict leaf already lives at an intermediate path (typical when a
    key was originally a label like ``auditLog.actionType: 'Action Type'``
    and the code later started referencing nested children like
    ``auditLog.actionType.create``), the leaf is replaced with a dict.
    The original leaf becomes orphaned -- the validator's orphan list will
    surface it for cleanup if it's still needed under a renamed key.
    """
    parts = dotted_key.split(".")
    for part in parts[:-1]:
        node = target.get(part)
        if not isinstance(node, dict):
            target[part] = {}
        target = target[part]
    target[parts[-1]] = value


def load_locale(lang: str) -> dict:
    path = LOCALES_DIR / lang / "translation.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def write_locale(lang: str, data: dict) -> None:
    path = LOCALES_DIR / lang / "translation.json"
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def list_locales() -> list[str]:
    return sorted(p.name for p in LOCALES_DIR.iterdir() if p.is_dir())


def cmd_extract() -> int:
    keys = extract_keys()
    print(json.dumps(keys, indent=2, ensure_ascii=False, sort_keys=True))
    return 0


def _delete_dotted(target: dict, dotted_key: str) -> bool:
    """Delete the leaf at ``dotted_key`` plus any newly-empty parent
    nodes.  Returns True if anything was removed."""
    parts = dotted_key.split(".")
    chain: list[tuple[dict, str]] = []
    node: object = target
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            return False
        chain.append((node, part))
        node = node[part]
    # Remove leaf, then walk back up unwinding empty intermediate dicts.
    parent, key = chain[-1]
    del parent[key]
    for i in range(len(chain) - 2, -1, -1):
        upper, ukey = chain[i]
        child = upper[ukey]
        if isinstance(child, dict) and not child:
            del upper[ukey]
        else:
            break
    return True


def cmd_strip_orphans() -> int:
    """Delete keys that are present in locale JSONs but not referenced in
    code (and not under a dynamic prefix).  Operates on every locale
    consistently -- a key is orphan only if no locale has a static-or-
    dynamic reference for it."""
    code_keys = set(extract_keys())
    removed_total = 0
    for lang in list_locales():
        data = load_locale(lang)
        flat = flatten(data)
        orphans = [k for k in (set(flat) - code_keys) if not _is_live(k, code_keys)]
        if not orphans:
            continue
        for key in orphans:
            _delete_dotted(data, key)
        write_locale(lang, data)
        print(f"OK: {lang} pruned {len(orphans)} orphan keys", file=sys.stderr)
        removed_total += len(orphans)
    print(f"\nTotal orphans removed: {removed_total}", file=sys.stderr)
    return 0


def _is_dynamic(key: str) -> bool:
    return any(key.startswith(prefix) for prefix in DYNAMIC_KEY_PREFIXES)


# i18next pluralisation turns ONE msgid into several catalog keys, each
# suffixed with a CLDR plural category: `x.days_one`, `x.days_other`, and for
# languages with richer rules `_zero/_two/_few/_many` (plus `_ordinal_*`).
# Code only ever names the BASE key -- t('x.days', { count }) -- and i18next
# picks the form at runtime, so every suffixed form looks unreferenced.
#
# Without this the validator reports them as orphans and `--strip-orphans`
# DELETES them, which means the tooling forbids correct pluralisation
# outright. That is how "1 days" reached a documentation screenshot.
_PLURAL_SUFFIX = re.compile(r"_(?:ordinal_)?(?:zero|one|two|few|many|other)$")


def _plural_base(key: str) -> str:
    """The key i18next was asked for, with any plural-category suffix removed."""
    return _PLURAL_SUFFIX.sub("", key)


def _is_live(key: str, code_keys) -> bool:
    """Is this locale key actually reachable from code?"""
    return (
        key in code_keys
        or _is_dynamic(key)
        # Only count the stripped form when it really is a plural suffix: a
        # base key that happens to end in "_one" is left alone because
        # _PLURAL_SUFFIX would not have matched it any differently.
        or (_plural_base(key) != key and _plural_base(key) in code_keys)
    )


def _print_head(keys: list[str]) -> None:
    """The first ten keys of a list, then a count of the rest (stderr)."""
    for key in keys[:10]:
        print(f"  - {key}", file=sys.stderr)
    if len(keys) > 10:
        print(f"  ... and {len(keys) - 10} more", file=sys.stderr)


def _seed_missing(lang: str, missing: list[str], code_keys) -> None:
    """Write a seed value for each missing key into ``lang``'s locale."""
    data = load_locale(lang)
    for key in missing:
        en_value = code_keys[key]
        if en_value:
            # Source code provided the en fallback inline -- use it.
            seeded = en_value if lang == "en" else f"[TODO] {en_value}"
        else:
            # Source code calls ``t('key')`` with no fallback string.
            # Don't seed an empty string -- Playwright + screen-reader
            # accessibility queries (getByRole heading by name)
            # render empty strings as nameless elements that cannot
            # be located.  Use a visible placeholder instead so the
            # gap surfaces during testing and translation review.
            seeded = f"[MISSING:{key}]"
        insert_dotted(data, key, seeded)
    write_locale(lang, data)
    print(f"  → seeded {len(missing)} keys", file=sys.stderr)


def _validate_locale(lang: str, code_keys, seed: bool) -> int:
    """Check (or seed) one locale; the number of failures it adds (0-2)."""
    failures = 0
    flat = flatten(load_locale(lang))
    missing = sorted(set(code_keys) - set(flat))
    # Dynamic-prefix keys are live even without a static reference.
    orphan = sorted(
        k for k in (set(flat) - set(code_keys)) if not _is_live(k, set(code_keys))
    )
    if missing:
        print(f"{lang}: {len(missing)} keys missing in locale", file=sys.stderr)
        _print_head(missing)
        if seed:
            _seed_missing(lang, missing, code_keys)
        else:
            failures += 1
    if orphan and not seed:
        # Phase 10 close-out (May 2026): orphans are a hard failure.
        # Run ``scripts/i18n_validate.py --strip-orphans`` to clean up.
        print(
            f"{lang} [FAIL]: {len(orphan)} orphan keys not referenced in code",
            file=sys.stderr,
        )
        _print_head(orphan)
        failures += 1
    return failures


def _print_validate_failure(failures: int) -> None:
    """The failure summary and the self-service fix for it (stderr)."""
    print(
        f"\nFAIL: {failures} locale(s) have missing or orphan keys",
        file=sys.stderr,
    )
    # An "orphan" is a key in translation.json with no *static* t('...')
    # reference.  There are exactly two legitimate causes -- spell out both so
    # this failure is self-service:
    print(
        "\nOrphan keys are NOT fixed by `make i18n-fix` -- deleting a\n"
        "translation is a judgment call, so pick the cause:\n"
        "  1. Genuinely unused (e.g. you deleted the component that used it)\n"
        "       -> make i18n-strip-orphans\n"
        "  2. Looked up dynamically, e.g. t(`foo.bar.${x}`), so the scanner\n"
        "     cannot see it and stripping would DELETE a real translation\n"
        "       -> add its prefix ('foo.bar.') to DYNAMIC_KEY_PREFIXES near\n"
        "          the top of scripts/i18n_validate.py\n"
        "\nMissing keys are different: those ARE fixed in one command with\n"
        "  make i18n-fix SERVICE=http://<host>:8765",
        file=sys.stderr,
    )


def cmd_validate(seed: bool) -> int:
    code_keys = extract_keys()
    locales = list_locales()
    failures = 0
    for lang in locales:
        failures += _validate_locale(lang, code_keys, seed)
    if failures and not seed:
        _print_validate_failure(failures)
        return 1
    # stdout, deliberately.  Failures go to stderr, but a SUCCESS report on
    # stderr makes "passing" and "produced no output at all" look identical
    # -- that is how `make i18n-validate` got mistaken for a dead target
    # (2026-08-05).  Aligned across all four repos.
    print("\nOK: every code-referenced key exists in every locale")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--extract", action="store_true")
    mode.add_argument("--validate", action="store_true")
    mode.add_argument("--seed", action="store_true")
    mode.add_argument("--strip-orphans", action="store_true")
    args = parser.parse_args()
    if args.extract:
        return cmd_extract()
    if args.strip_orphans:
        return cmd_strip_orphans()
    return cmd_validate(seed=args.seed)


if __name__ == "__main__":
    sys.exit(main())
