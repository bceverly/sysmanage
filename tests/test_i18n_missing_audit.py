# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The MISSING-placeholder audit (a phase exit criterion): it must catch the
placeholder in English AND its translations, which the other gates passed
(the Updates page's "Waiting" tooltip, 2026-12-03)."""

import importlib.util
import json
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "i18n_missing_audit",
    Path(__file__).resolve().parent.parent / "scripts" / "i18n_missing_audit.py",
)
audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(audit)


def _locales(tmp_path, values):
    for lang, value in values.items():
        path = tmp_path / "frontend" / "locales" / lang
        path.mkdir(parents=True)
        (path / "translation.json").write_text(
            json.dumps({"updates": {"waiting": {"behind": value, "ok": "Fine"}}}),
            encoding="utf-8",
        )


def test_the_placeholder_and_its_translations_are_found(tmp_path):
    _locales(tmp_path, {
        "en": "[MISSING:updates.waiting.behind]",
        "de": "[FEHLEND: updates.warten.hinter]",
        "zh_CN": "[缺失：updates.waiting.behind]",
        "ko": "[업데이트 대기 중 지연]",
        "fr": "En attente de {{task}}.",
    })  # fmt: skip
    found = {
        (Path(f).parent.name, why) for f, _k, _v, why in audit.audit([str(tmp_path)])
    }
    assert found == {("en", "missing_placeholder"), ("de", "bracketed_key"),
                     ("zh_CN", "bracketed_key")}  # fmt: skip
    # ko is wholly bracketed, but so is this English: only flagged when the
    # English is real text


def test_a_wholly_bracketed_translation_of_real_english_is_found(tmp_path):
    _locales(tmp_path, {"en": "Waiting for {{task}}.", "ko": "[업데이트 대기 중 지연]",
                        "ja": "{{task}} を待っています。"})  # fmt: skip
    found = audit.audit([str(tmp_path)])
    assert [(Path(f).parent.name, why) for f, _k, _v, why in found] == [
        ("ko", "wholly_bracketed")
    ]


def test_gettext_catalogs_and_flat_locale_files(tmp_path):
    po = tmp_path / "locales" / "de" / "LC_MESSAGES"
    po.mkdir(parents=True)
    (po / "messages.po").write_text(
        'msgid "Host not found"\nmsgstr "[FEHLEND: errors.host.not_found]"\n\n'
        'msgid "Saved"\nmsgstr "Gespeichert"\n', encoding="utf-8")  # fmt: skip
    flat = tmp_path / "docs" / "locales"
    flat.mkdir(parents=True)
    (flat / "en.json").write_text(json.dumps({"a": {"b": "Title"}}), encoding="utf-8")
    (flat / "zh_TW.json").write_text(json.dumps({"a": {"b": "[缺少：a.b]"}}),
                                     encoding="utf-8")  # fmt: skip
    reasons = sorted(why for _f, _k, _v, why in audit.audit([str(tmp_path)]))
    assert reasons == ["bracketed_key", "bracketed_key"]


def test_clean_files_pass(tmp_path):
    _locales(
        tmp_path, {"en": "Waiting [beta]: see docs", "de": "Wartet [Beta]: siehe Doku"}
    )
    assert audit.audit([str(tmp_path)]) == []
    assert audit.main([str(tmp_path)]) == 0
