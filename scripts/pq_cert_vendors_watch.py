# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Core of the post-quantum certificate vendor watch (28.29).

Turns a fetched source into a comparable snapshot -- the matching entries of
an RSS/Atom feed, or the matching lines of an HTML page with the markup,
scripts and whitespace taken out -- and compares it with the recorded one.
Used by scripts/check_pq_cert_vendors.py; no network here.
"""

import hashlib
import html
import re
from typing import Dict, List, Optional

from defusedxml import ElementTree

ATOM = "{http://www.w3.org/2005/Atom}"
MAX_LINES = 200
MAX_LINE = 300
_DROP = re.compile(
    r"<(script|style|noscript|svg|template)\b[^>]*>.*?</\1\s*>", re.I | re.S
)
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_BREAK = re.compile(
    r"</?(br|p|div|li|h[1-6]|tr|td|th|section|article|nav|header|footer|main"
    r"|aside|ul|ol|table|dd|dt|blockquote|pre|figure)\b[^>]*>",
    re.I,
)
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"[ \t\r\f\v\xa0]+")


class SourceError(ValueError):
    """A fetched source could not be parsed as its kind says."""


def page_lines(text: str, match: Optional[str] = None) -> List[str]:
    """The visible text lines of an HTML page that match ``match`` (all
    when None), whitespace collapsed, each kept once, in page order."""
    body = _COMMENT.sub(" ", _DROP.sub(" ", text))
    body = html.unescape(_TAG.sub(" ", _BREAK.sub("\n", body)))
    pattern = re.compile(match) if match else None
    seen, lines = set(), []
    for raw in body.split("\n"):
        line = _SPACE.sub(" ", raw).strip()
        if len(line) < 3 or line in seen:
            continue
        if pattern and not pattern.search(line):
            continue
        seen.add(line)
        lines.append(line[:MAX_LINE])
    return lines[:MAX_LINES]


def _text(node, path) -> str:
    found = node.find(path)
    return (found.text or "").strip() if found is not None and found.text else ""


def _atom_link(entry) -> str:
    for link in entry.findall(f"{ATOM}link"):
        if link.get("rel", "alternate") == "alternate" and link.get("href"):
            return link.get("href")
    return ""


def _rss_entries(root) -> List[Dict]:
    items = []
    for item in root.iter("item"):
        link = _text(item, "link")
        items.append(
            {
                "id": _text(item, "guid") or link or _text(item, "title"),
                "title": _text(item, "title"),
                "link": link,
                "body": _text(item, "description"),
            }
        )
    return items


def _atom_entries(root) -> List[Dict]:
    items = []
    for entry in root.iter(f"{ATOM}entry"):
        link = _atom_link(entry)
        body = _text(entry, f"{ATOM}content") or _text(entry, f"{ATOM}summary")
        items.append(
            {
                "id": _text(entry, f"{ATOM}id") or link,
                "title": _text(entry, f"{ATOM}title"),
                "link": link,
                "body": body,
            }
        )
    return items


def feed_entries(
    text: str, match: Optional[str] = None, titles_only: bool = False
) -> List[Dict]:
    """``[{id, title, link}]`` of the feed's entries whose title (or, unless
    ``titles_only``, text) matches ``match`` (all when None).  Raises
    SourceError for a non-feed."""
    try:
        root = ElementTree.fromstring(text.encode("utf-8"))
    except Exception as error:  # defusedxml raises several kinds
        raise SourceError(f"not an RSS or Atom feed: {error}") from error
    items = _atom_entries(root) if root.tag == f"{ATOM}feed" else _rss_entries(root)
    if not items and root.tag not in (f"{ATOM}feed", "rss", "rdf:RDF"):
        raise SourceError(f"not an RSS or Atom feed (root element {root.tag})")
    pattern = re.compile(match) if match else None
    kept = []
    for item in items:
        haystack = (
            item["title"]
            if titles_only
            else f"{item['title']}\n{html.unescape(item['body'])}"
        )
        if item["id"] and (pattern is None or pattern.search(haystack)):
            kept.append(
                {
                    "id": item["id"],
                    "title": item["title"][:MAX_LINE],
                    "link": item["link"],
                }
            )
    return kept


def snapshot(source: Dict, text: str) -> Dict:
    """What is recorded for one source: entries (feed) or lines (page),
    plus a SHA-256 over them."""
    match = source.get("match")
    if source.get("kind") == "feed":
        entries = feed_entries(text, match, source.get("scope") == "title")
        digest = "\n".join(sorted(entry["id"] for entry in entries))
        return {
            "kind": "feed",
            "entries": entries,
            "sha256": hashlib.sha256(digest.encode()).hexdigest(),
        }
    lines = page_lines(text, match)
    return {
        "kind": "page",
        "lines": lines,
        "sha256": hashlib.sha256("\n".join(lines).encode()).hexdigest(),
    }


def changes(recorded: Dict, current: Dict) -> Optional[Dict]:
    """What is new since ``recorded``, or None when nothing that matters
    changed.  A feed changes only by NEW matching entries (feeds roll old
    ones off); a page by any added or removed matching line."""
    if recorded.get("kind") != current.get("kind"):
        return {"kind_changed": True, "added": [], "removed": []}
    if current["kind"] == "feed":
        known = {entry["id"] for entry in recorded.get("entries", [])}
        new = [entry for entry in current["entries"] if entry["id"] not in known]
        return (
            {"added": [e["title"] or e["id"] for e in new], "removed": []}
            if new
            else None
        )
    if recorded.get("sha256") == current.get("sha256"):
        return None
    before, after = recorded.get("lines", []), current.get("lines", [])
    return {
        "added": [line for line in after if line not in before],
        "removed": [line for line in before if line not in after],
    }
