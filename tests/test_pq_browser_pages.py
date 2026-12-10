# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.
"""The "your browser is too old" pages (scripts/render_pq_browser_pages.py)
and the nginx lines that send a classical browser to them."""

import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

_spec = importlib.util.spec_from_file_location(
    "render_pq_browser_pages", ROOT / "scripts" / "render_pq_browser_pages.py"
)
pages = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pages)

import render_nginx_configs  # noqa: E402  pylint: disable=wrong-import-position


def test_every_language_has_a_current_page():
    """A catalog change without re-rendering fails here (and every locale the
    UI has gets a page)."""
    on_disk = {
        p.name
        for p in (ROOT / "frontend" / "public" / "locales").iterdir()
        if p.is_dir()
    }
    assert set(pages.LANG_TAGS) == on_disk
    assert pages.main(["--check"]) == 0


@pytest.mark.parametrize("language", sorted(pages.LANG_TAGS))
def test_a_page_is_self_contained(language):
    """Served over a connection the server refuses for everything else: no
    scripts, nothing fetched from elsewhere, nothing that sets a cookie or
    takes input."""
    text = (ROOT / "frontend" / "public" / "pq-browser" / f"{language}.html").read_text(
        encoding="utf-8"
    )
    lowered = text.lower()
    for forbidden in ("<script", "<link", "<img", "<form", "<iframe", "src=", "url("):
        assert forbidden not in lowered, (language, forbidden)
    assert not re.search(r"https?://", lowered), language
    assert f'lang="{pages.LANG_TAGS[language]}"' in text
    assert ('dir="rtl"' in text) == (language in pages.RTL)


def test_html_in_a_translation_is_escaped(tmp_path, monkeypatch):
    """A translation carrying markup is shown as text, never parsed."""
    catalog = tmp_path / "de"
    catalog.mkdir()
    values = {key: f"<script>{key}</script>" for key in pages.KEYS}
    (catalog / "translation.json").write_text(
        json.dumps({"postQuantum": {"browserPage": values}}), encoding="utf-8"
    )
    monkeypatch.setattr(pages, "LOCALES", tmp_path)
    text = pages.render("de")
    assert "<script" not in text
    assert "&lt;script&gt;title&lt;/script&gt;" in text


def test_a_missing_key_says_how_to_fix_it(tmp_path, monkeypatch):
    (tmp_path / "fr").mkdir()
    (tmp_path / "fr" / "translation.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(pages, "LOCALES", tmp_path)
    with pytest.raises(SystemExit, match="make translate"):
        pages.render("fr")


def test_nginx_sends_a_classical_browser_to_the_page():
    snippet = "\n".join(render_nginx_configs.PQ_SNIPPET)
    assert (
        'if ($sysmanage_pq_gate = "rc") { return 302 '
        "/pq-browser/$sysmanage_pq_lang.html; }" in snippet
    )
    # The page itself, and the package trees, are never redirected.
    assert "^/(pq-browser|airgap-repo|airgap-tools)/" in snippet
    # Agents go to the server, which records the attempt and answers 426.
    assert (
        'if ($sysmanage_pq_gate = "rca") { rewrite ^ /api/agent/pq-refused' in snippet
    )


def test_nginx_picks_only_languages_that_have_a_page():
    snippet = "\n".join(render_nginx_configs.PQ_SNIPPET)
    listed = re.search(r'\$http_accept_language ~ "\^\(([a-z|]+)\)"', snippet)
    assert listed, "the language line moved"
    chosen = set(listed.group(1).split("|")) | {"en", "zh_CN", "zh_TW"}
    assert chosen == set(pages.LANG_TAGS)
