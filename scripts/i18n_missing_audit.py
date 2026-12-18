#!/usr/bin/env python3
# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Audit every locale file for seeding placeholders that leaked into values.

A seeding step that cannot find a key's English writes ``[MISSING:the.key]``
as the value; the translator then translates the placeholder, so the other
languages hold ``[FEHLEND: updates.warten.hinter]``, ``[缺失：...]``, or a
bracketed phrase with no key at all (Korean, Arabic) -- and the UI shows that
instead of the code's own English.  The other i18n gates passed all of it
(the Updates page's "Waiting" tooltip, 2026-12-03).

Flags, in every JSON locale and gettext catalog of the four repos:

* any ``[MISSING`` at all;
* a bracketed ``label: dotted.key`` in any language (ASCII or full-width
  colon);
* a value wholly in brackets whose English is not.

A phase's exit criteria require this audit to come back clean.

    python scripts/i18n_missing_audit.py            # sysmanage + sibling repos
    python scripts/i18n_missing_audit.py ROOT...    # only these trees
"""

import json
import os
import re
import sys
from typing import Dict, Iterator, List, Optional, Tuple

MISSING = "[MISSING"
# [label: some.dotted.key] / [label：some.dotted.key] in any script.
KEYISH = re.compile(r"\[[^\[\]]{0,40}[:：]\s*[A-Za-z_][\w-]*(?:\.[\w-]+)+\s*\]")
WHOLLY_BRACKETED = re.compile(r"^\s*\[[^\[\]]+\]\s*\Z")
SKIP_DIRS = {"node_modules", ".git", ".venv", "dist", "plugin-dist", "build",
             "__pycache__", ".venv-semgrep", ".venv-safety"}  # fmt: skip
SIBLINGS = ("sysmanage-agent", "sysmanage-professional-plus", "sysmanage-docs")

Finding = Tuple[str, str, str, str]  # file, key, value, why


def _flat(node, prefix="") -> Iterator[Tuple[str, str]]:
    if isinstance(node, dict):
        for key, val in node.items():
            yield from _flat(val, f"{prefix}{key}.")
    elif isinstance(node, str):
        yield prefix.rstrip("."), node


def _po(path: str) -> Dict[str, str]:
    """msgid -> msgstr of a gettext catalog (enough for this audit)."""
    out, msgid, msgstr, field = {}, None, None, None
    with open(path, encoding="utf-8", errors="replace") as handle:
        for raw in handle:
            line = raw.strip()
            if line.startswith("msgid "):
                if msgid is not None and msgstr is not None:
                    out[msgid] = msgstr
                msgid, msgstr, field = _unq(line[6:]), None, "id"
            elif line.startswith("msgstr "):
                msgstr, field = _unq(line[7:]), "str"
            elif line.startswith('"') and field == "id" and msgid is not None:
                msgid += _unq(line)
            elif line.startswith('"') and field == "str" and msgstr is not None:
                msgstr += _unq(line)
    if msgid is not None and msgstr is not None:
        out[msgid] = msgstr
    return out


def _unq(text: str) -> str:
    text = text.strip()
    return text[1:-1] if len(text) >= 2 and text[0] == text[-1] == '"' else text


def why(value: str, english: Optional[str]) -> Optional[str]:
    """The reason ``value`` is a leaked placeholder, or None."""
    if MISSING in value:
        return "missing_placeholder"
    if KEYISH.search(value):
        return "bracketed_key"
    if english is not None and WHOLLY_BRACKETED.match(value) \
            and not WHOLLY_BRACKETED.match(english):  # fmt: skip
        return "wholly_bracketed"
    return None


def _load(path: str):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _locale_langs(top: str, dirs: List[str], files: List[str]) -> Dict[str, str]:
    """{lang: path} of one ``locales`` directory: ``<lang>.json`` files plus
    ``<lang>/translation.json``."""
    langs = {}
    for name in files:
        if name.endswith(".json") and not name.startswith("."):
            langs[name[:-5]] = os.path.join(top, name)
    for sub in dirs:
        for name in ("translation.json",):
            path = os.path.join(top, sub, name)
            if os.path.isfile(path):
                langs[sub] = path
    return langs


def _json_sets(root: str) -> Iterator[Tuple[str, Dict[str, str]]]:
    """(directory, {lang: path}) for each JSON locale set under ``root``:
    ``locales/<lang>/*.json`` and ``locales/<lang>.json``."""
    for top, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        if os.path.basename(top) != "locales":
            continue
        langs = _locale_langs(top, dirs, files)
        if "en" in langs:
            yield top, langs


def _po_sets(root: str) -> Iterator[str]:
    for top, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in files:
            if name.endswith(".po"):
                yield os.path.join(top, name)


def _audit_json_set(langs: Dict[str, str]) -> List[Finding]:
    """Findings in one JSON locale set."""
    found: List[Finding] = []
    try:
        english = dict(_flat(_load(langs["en"])))
    except (OSError, ValueError):
        return found
    for lang, path in sorted(langs.items()):
        try:
            values = dict(_flat(_load(path)))
        except (OSError, ValueError):
            continue
        for key, value in values.items():
            reason = why(value, None if lang == "en" else english.get(key))
            if reason:
                found.append((path, key, value, reason))
    return found


def _audit_po(path: str) -> List[Finding]:
    """Findings in one gettext catalog."""
    found: List[Finding] = []
    for msgid, msgstr in _po(path).items():
        reason = why(msgstr, msgid) if msgid else None
        if reason:
            found.append((path, msgid[:60], msgstr, reason))
    return found


def audit(roots: List[str]) -> List[Finding]:
    found: List[Finding] = []
    for root in roots:
        for _top, langs in _json_sets(root):
            found += _audit_json_set(langs)
        for path in _po_sets(root):
            found += _audit_po(path)
    return found


def main(argv: List[str]) -> int:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    roots = argv or [here] + [
        p
        for p in (os.path.join(os.path.dirname(here), s) for s in SIBLINGS)
        if os.path.isdir(p)
    ]
    found = audit(roots)
    for path, key, value, reason in found:
        print(f"{path}: {key} = {value[:100]!r} ({reason})")
    print(f"i18n MISSING audit: {len(found)} leaked placeholder(s) in "
          f"{len(roots)} tree(s)")  # fmt: skip
    if found:
        print(
            "Fix: put the real English in en (the code's default), set every other "
            "language to '[TODO] <English>', then translate and verify."
        )
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
