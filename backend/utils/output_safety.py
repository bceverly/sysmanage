# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Helpers that keep stored or fetched text inert where it is written out.

ROADMAP 28.5 (web application review).  Audit entries, host names, package
names and anything else an agent or an anonymous login attempt can put in
the database reach exports and documents:

* ``csv_cell``  -- a CSV cell a spreadsheet shows and never runs as a formula
  (a leading ``= + - @`` tab or CR gets a ``'`` in front, the OWASP advice).
* ``pdf_text``  -- text for a ReportLab ``Paragraph``, which parses its input
  as markup: ``<img src=...>`` would make the server open a file or URL and
  an unbalanced ``<`` fails the whole document.
* ``check_http_url`` -- a URL an administrator gives the server to fetch or
  the console to link to: http or https with a host, nothing else
  (no ``file:``, ``gopher:``, ``javascript:``).  Private addresses stay
  allowed on purpose: on-premises and air-gapped installs point at
  internal hosts.
* ``excerpt``   -- at most a few hundred characters of a fetched body, for
  an error message, so a fetch never turns into a way to read a page.
"""

import html
from typing import Optional
from urllib.parse import urlsplit

FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
HTTP_SCHEMES = ("http", "https")
EXCERPT_CHARS = 200


def csv_cell(value) -> str:
    """``value`` as a CSV cell a spreadsheet will show, never run."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(FORMULA_START) else text


def pdf_text(value) -> str:
    """``value`` escaped for a ReportLab ``Paragraph`` (no markup kept)."""
    return html.escape("" if value is None else str(value), quote=False)


def check_http_url(value: Optional[str]) -> Optional[str]:
    """The stripped URL when it is http(s) with a host; ``None`` when empty.

    Raises ``ValueError`` for any other scheme, a missing host, or control
    characters (a CR or LF would split a request line or a header)."""
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        raise ValueError("URL contains control characters")
    parts = urlsplit(text)
    if parts.scheme.lower() not in HTTP_SCHEMES:
        raise ValueError("URL must start with http:// or https://")
    if not parts.hostname:
        raise ValueError("URL has no host")
    return text


def excerpt(text: Optional[str], limit: int = EXCERPT_CHARS) -> str:
    """The first ``limit`` characters of ``text`` (an ellipsis when cut)."""
    body = text or ""
    return body if len(body) <= limit else body[:limit] + "..."
