# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Regression tests: validation regexes must not accept a trailing newline.

In Python ``$`` also matches just before a final "\\n", so a validator written
``^...$`` and applied with ``.match`` lets "value\\n" through.  Every
validator below now ends in ``\\Z``; each case checks that the good value
still passes and that the same value with a trailing newline is refused.
"""

import argparse
import importlib
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
UUID = "0123abcd-0123-4abc-8def-0123456789ab"
HEX64 = "a" * 64

# (module, attribute, a value the pattern accepts)
BACKEND_CASES = [
    ("backend.persistence.models.asset_discovery", "_RANDOM_NAME", UUID),
    ("backend.api.backups_targets", "_DATASET", "tank/backups"),
    ("backend.api.backups_targets", "_SEAL_PATH", "/srv/seals"),
    ("backend.api.backups_targets", "_ACCOUNT_NAME", "restate"),
    ("backend.api.child_host_sizing", "_SIZE_RE", "4GiB"),
    ("backend.api.backups", "_HOOK_NAME", "postgres"),
    ("backend.api.backups", "_SNAPSHOT_NAME", "2026-12-17T00:00:00"),
    ("backend.api.backups_drift", "_SNAPSHOT", "snap-1"),
    ("backend.api.backups_browse", "_SNAPSHOT", "snap-1"),
    ("backend.websocket.inbound_identity", "_HOSTNAME", "host.example.com"),
    ("backend.services.backup_proxy_limits", "_RULE", "08-18 2MiB/s"),
    ("backend.services.release_upgrade_service", "_VERSION", "24.04"),
    ("backend.services.backup_proxy", "_HOSTNAME", "storage.example.com"),
    ("backend.services.backup_proxy", "_SHA256", HEX64),
    ("backend.services.held_asset_tags", "_UUID", UUID),
    ("backend.services.backup_results", "_SNAPSHOT_NAME", "snap-1"),
    ("backend.services.backup_gone_runs", "_LAYOUT", "host.example.com-0123abcd"),
    ("backend.services.cloud_backup_jobs", "_EMAIL", "a@example.com"),
    ("backend.services.cloud_backup_jobs", "_LIBRARY", "PrimarySync"),
    ("backend.services.cloud_backup_jobs", "_DIR", "icloud-0123abcd"),
    ("backend.services.cloud_backup_jobs", "_CODE", "123456"),
    ("backend.services.release_upgrade_methods", "_CODE", "not_supported"),
    ("backend.services.release_upgrade_methods", "_VERSION", "24.04"),
    ("backend.services.backup_transfer", "_NAME", "clone-1"),
    ("backend.services.asset_tag_scheme", "_TAG_CHARS", "GDR-000042"),
    ("backend.services.asset_tag_scheme", "_AFFIX_CHARS", "GDR"),
    ("backend.services.backup_breakglass", "_FINGERPRINT", "A" * 40),
    ("backend.services.backup_host_reply", "_HOOK_NAME", "postgres"),
    ("backend.services.first_boot_snippets", "_CREDENTIAL_RE", "abcdefgh"),
    ("backend.services.first_boot_snippets", "_FINGERPRINT_RE", HEX64),
    ("backend.services.apk_mirror_plans", "_REPO_NAME", "main"),
    ("backend.services.backup_server_paths", "_LOOPBACK", "http://127.0.0.1:8080"),
    ("backend.services.backup_job_files", "_REPO_DIR", "host-0123abcd"),
    ("backend.services.backup_offsite", "_BUCKET", "my-bucket"),
    ("backend.services.backup_offsite", "_REGION", "us-east-1"),
    ("backend.services.backup_offsite", "_PREFIX", "site/a"),
    # A made-up key, assembled so no scanner reads it as a real one.
    ("backend.services.backup_offsite", "_ACCESS_KEY", "AKIA" + "ABCDEFGHIJKLMNOP"),
    ("backend.i18n", "_LANGUAGE_TAG", "en-US"),
]

SCRIPT_CASES = [
    ("release", "VERSION_RE", "1.2.3.4"),
    ("release", "TAG_RE", "refs/tags/v1.2.3.4"),
    ("clock_skew_proof", "_SSH_TARGET", "admin@host.example.com"),
    ("i18n_verify", "_LOCALE", "pt_BR"),
    ("i18n_check_msgid_style", "KEY_SHAPED", "a.b"),
    ("i18n_check_msgid_style", "LOCALE_CODE", "pt_BR"),
]


def _script(name):
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(
        f"dollar_anchor_{name}", SCRIPTS / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _check(pattern, good):
    assert pattern.match(good), good
    assert not pattern.match(good + "\n"), good


@pytest.mark.parametrize("module,attr,good", BACKEND_CASES)
def test_backend_validator_refuses_trailing_newline(module, attr, good):
    # nosemgrep: python.lang.security.audit.non-literal-import.non-literal-import -- module names come from BACKEND_CASES above
    _check(getattr(importlib.import_module(module), attr), good)


@pytest.mark.parametrize("module,attr,good", SCRIPT_CASES)
def test_script_validator_refuses_trailing_newline(module, attr, good):
    _check(getattr(_script(module), attr), good)


def test_builder_tag_regex_refuses_trailing_newline():
    from backend.services import asset_tag_scheme as scheme_mod

    scheme = scheme_mod.Scheme(
        mode=scheme_mod.MODE_BUILDER, prefix="GDR", separator="-", digits=6
    )
    assert scheme_mod.conformance(scheme, "GDR-000042") is None
    assert scheme_mod.conformance(scheme, "GDR-000042\n") is not None


def test_snippet_credential_newline_never_reaches_the_config():
    """The credential is written into the agent's YAML config."""
    from backend.services import first_boot_snippets

    assert first_boot_snippets.check_credential("abcdefgh") == "abcdefgh"
    with pytest.raises(first_boot_snippets.SnippetInputError):
        first_boot_snippets.check_credential("abcdefgh\n")


def test_agent_hostname_with_newline_is_dropped():
    from backend.websocket import inbound_identity

    assert inbound_identity.clean_hostname("host.example.com") == "host.example.com"
    assert inbound_identity.clean_hostname("host.example.com\n") is None


def test_proxy_pin_with_newline_is_not_a_sha256():
    """Pins are sent to agents and written into restate-proxy grants."""
    from backend.services import backup_proxy

    assert backup_proxy.is_sha256(HEX64)
    assert not backup_proxy.is_sha256(HEX64 + "\n")


def test_cloud_account_dir_with_newline_is_refused():
    from backend.services import cloud_backup_jobs

    assert cloud_backup_jobs.valid_dir("icloud-0123abcd") == "icloud-0123abcd"
    with pytest.raises(cloud_backup_jobs.CloudBackupRefused):
        cloud_backup_jobs.valid_dir("icloud-0123abcd\n")


def test_provisioner_role_with_newline_never_reaches_sql():
    module = _script("provision_bootstrap")
    good = module._provisioner_sql(argparse.Namespace(provisioner_user="prov"), "pw")
    assert "prov" in good
    with pytest.raises(SystemExit):
        module._provisioner_sql(argparse.Namespace(provisioner_user="prov\n"), "pw")


def test_installer_names_with_newline_are_refused():
    module = _script("_sysmanage_secure_installation")
    assert module.is_valid_unix_username("bryan")
    assert not module.is_valid_unix_username("bryan\n")
    assert module.validate_email("a@example.com")
    assert not module.validate_email("a@example.com\n")
