# Copyright (c) 2024-2027 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Key extraction in scripts/i18n_validate.py ignores test files.

Tests call ``t()`` with made-up keys; walking them seeded ``[MISSING:greeting]``
and three others into every shipped catalog.
"""

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "i18n_validate.py"


@pytest.fixture(scope="module")
def mod():
    spec = importlib.util.spec_from_file_location("i18n_validate", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "path",
    [
        "src/i18n/__tests__/lateCatalog.test.tsx",
        "src/__tests__/Components/Nav.tsx",
        "src/Components/Nav.test.tsx",
        "src/Pages/Hosts.spec.ts",
    ],
)
def test_test_files_are_skipped(mod, path):
    assert mod._is_test_file(Path(path)) is True


@pytest.mark.parametrize(
    "path", ["src/Pages/Hosts.tsx", "src/Services/testConnection.ts"]
)
def test_application_files_are_read(mod, path):
    assert mod._is_test_file(Path(path)) is False


def test_no_test_only_key_is_extracted(mod):
    keys = mod.extract_keys()
    for leaked in ("greeting", "pluginOnlyKey", "nav.gated", "nav.plain"):
        assert leaked not in keys


def test_a_string_raw_default_is_read_with_its_backslashes(mod, tmp_path):
    source = tmp_path / "Alert.tsx"
    source.write_text(
        "t('a.win', String.raw`Move it aside (C:\\ProgramData\\SysManage).`);\n"
        "t('a.next', 'Plain');\n",
        encoding="utf-8",
    )
    found = mod._extract_from_file(source)
    assert found["a.win"] == "Move it aside (C:\\ProgramData\\SysManage)."
    assert found["a.next"] == "Plain"


def test_an_interpolated_string_raw_is_not_taken_as_a_default(mod, tmp_path):
    source = tmp_path / "Alert.tsx"
    source.write_text("t('a.dyn', String.raw`C:\\${dir}`);\n", encoding="utf-8")
    assert not mod._extract_from_file(source).get("a.dyn")


def test_the_certificate_refused_defaults_are_extracted(mod):
    found = mod._extract_from_file(
        _SCRIPT.parents[1]
        / "frontend/src/Components/HostDetail/CertificateRefusedAlert.tsx"
    )
    for key in ("wrongHost", "untrusted"):
        value = found[f"hosts.certificateRefused.{key}"]
        assert "C:\\ProgramData\\SysManage on Windows" in value
