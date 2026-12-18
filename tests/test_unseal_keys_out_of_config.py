# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""OpenBAO unseal keys never live in the SysManage config (ROADMAP 25.9).

The config is readable by the service and copied into backups, so a key there
opens OpenBAO for anyone holding a copy.  Packaged installs already unseal
from the root-only /var/lib/openbao/init.json; source installs used to write
the key into the YAML as well.  Covered here: the source installer moves it
out, the server warns while one is left, and the init/unseal one-shot supports
an auto-unseal seal (transit / KMS) without ever submitting a key.
"""

import importlib.util
import json
import logging
import os
import sys
from pathlib import Path

import pytest
import yaml

from backend.startup.deployment_guards import (
    enforce_deployment_invariants,
    unseal_key_warning,
)

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX file modes on the key files"
)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- the server's warning -------------------------------------------------


def test_a_config_with_an_unseal_key_draws_a_warning_naming_the_fix():
    message = unseal_key_warning({"vault": {"server": {"unseal_keys": ["k"]}}})
    assert "vault.server.unseal_keys" in message
    assert "/var/lib/openbao/init.json" in message
    # The warning names the setting, never the key.
    assert "'k'" not in message and '"k"' not in message


@pytest.mark.parametrize(
    "config",
    [{}, None, {"vault": None}, {"vault": {"server": {"unseal_keys": []}}}],
)
def test_a_config_without_one_is_quiet(config):
    assert unseal_key_warning(config) == ""


def test_startup_logs_the_warning(monkeypatch, caplog):
    monkeypatch.setattr(
        "backend.services.server_config_service.get_server_role", lambda: "standard"
    )
    monkeypatch.setattr(
        "backend.services.server_config_service.get_federation_role", lambda: "none"
    )
    monkeypatch.setattr("backend.config.config.is_multitenancy_enabled", lambda: False)
    monkeypatch.setattr(
        "backend.config.config.get_config",
        lambda: {"vault": {"server": {"unseal_keys": ["k"]}}},
    )
    with caplog.at_level(logging.WARNING):
        enforce_deployment_invariants()
    assert "vault.server.unseal_keys" in caplog.text


# --- the source installer moves the key out ---------------------------------


@pytest.fixture
def installer(tmp_path, monkeypatch):
    module = _load(
        "secure_installation", ROOT / "scripts" / "_sysmanage_secure_installation.py"
    )
    monkeypatch.setattr(module, "project_root", tmp_path)
    monkeypatch.setattr(module, "fix_file_ownership", lambda _path: None)
    return module


def _config(tmp_path, keys):
    path = tmp_path / "sysmanage-dev.yaml"
    path.write_text(
        yaml.safe_dump({"vault": {"token": "t", "server": {"unseal_keys": keys}}})
    )
    return path


def test_the_key_moves_to_vault_credentials_and_leaves_the_config(tmp_path, installer):
    config = _config(tmp_path, ["the-key"])
    assert installer.move_unseal_keys_out_of_config(str(config)) is True
    assert "unseal_keys" not in config.read_text()
    assert "the-key" not in config.read_text()
    creds = tmp_path / ".vault_credentials"
    assert "UNSEAL_KEY=the-key" in creds.read_text()
    assert oct(creds.stat().st_mode & 0o777) == "0o600"
    # The rest of the config is kept.
    assert yaml.safe_load(config.read_text())["vault"]["token"] == "t"


def test_an_existing_credentials_key_is_not_overwritten(tmp_path, installer):
    creds = tmp_path / ".vault_credentials"
    creds.write_text("UNSEAL_KEY=original\nROOT_TOKEN=r\n")
    os.chmod(creds, 0o600)
    config = _config(tmp_path, ["stale-copy"])
    installer.move_unseal_keys_out_of_config(str(config))
    assert creds.read_text() == "UNSEAL_KEY=original\nROOT_TOKEN=r\n"
    assert "stale-copy" not in config.read_text()


def test_a_clean_config_is_left_untouched(tmp_path, installer):
    path = tmp_path / "sysmanage-dev.yaml"
    path.write_text("# my comment\nvault:\n  token: t\n")
    assert installer.move_unseal_keys_out_of_config(str(path)) is False
    assert path.read_text() == "# my comment\nvault:\n  token: t\n"
    assert not (tmp_path / ".vault_credentials").exists()


def test_a_fresh_install_writes_no_key_to_the_config(tmp_path, installer, monkeypatch):
    monkeypatch.setattr(installer, "server_token", lambda root: "app-token")
    path = tmp_path / "sysmanage-dev.yaml"
    path.write_text("{}\n")
    installer.update_config_with_vault(str(path), "the-key", "root-token")
    assert "the-key" not in path.read_text()
    assert "unseal_keys" not in path.read_text()
    # 28.5: the server's least-privilege token, never the root token
    assert "root-token" not in path.read_text()
    assert yaml.safe_load(path.read_text())["vault"]["token"] == "app-token"


# --- auto-unseal in the init/unseal one-shot --------------------------------


@pytest.fixture
def unseal():
    return _load("openbao_init_unseal", ROOT / "scripts" / "openbao_init_unseal.py")


class _Bao:
    """A fake OpenBAO: ``seal_type`` is "shamir" or an auto-unseal seal."""

    def __init__(self, seal_type="transit", initialized=False, unseals=True):
        self.seal_type = seal_type
        self.initialized = initialized
        self.unseals = unseals
        self.sealed = True
        self.calls = []

    def __call__(self, addr, path, method="GET", payload=None, **_):
        self.calls.append((method, path, payload))
        if path == "/v1/sys/seal-status":
            if self.initialized and self.seal_type != "shamir" and self.unseals:
                self.sealed = False
            return 200, {
                "type": self.seal_type,
                "recovery_seal": self.seal_type != "shamir",
                "initialized": self.initialized,
                "sealed": self.sealed,
            }
        if path == "/v1/sys/init":
            self.initialized = True
            if self.seal_type == "shamir":
                return 200, {"root_token": "root", "keys_base64": ["unseal-key"]}
            return 200, {"root_token": "root", "recovery_keys_base64": ["recovery"]}
        if path == "/v1/sys/unseal":
            self.sealed = False
            return 200, {"sealed": False}
        return 404, None


def test_auto_unseal_initializes_with_a_recovery_key_and_submits_none(
    unseal, monkeypatch, tmp_path
):
    bao = _Bao("transit")
    monkeypatch.setattr(unseal, "_api", bao)
    keyfile = tmp_path / "init.json"
    assert unseal._ensure_unsealed("http://bao", str(keyfile)) == 0
    init = [c for c in bao.calls if c[1] == "/v1/sys/init"]
    assert init[0][2] == {"recovery_shares": 1, "recovery_threshold": 1}
    assert not [c for c in bao.calls if c[1] == "/v1/sys/unseal"]
    material = json.loads(keyfile.read_text())
    assert material == {"root_token": "root", "recovery_keys": ["recovery"]}
    assert oct(keyfile.stat().st_mode & 0o777) == "0o600"


def test_auto_unseal_that_cannot_reach_its_key_service_says_so(
    unseal, monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(unseal, "_api", _Bao("awskms", initialized=True, unseals=False))
    monkeypatch.setattr(unseal, "AUTO_UNSEAL_WAIT_SECONDS", 0)
    assert unseal._ensure_unsealed("http://bao", str(tmp_path / "init.json")) == 1
    err = capsys.readouterr().err
    assert "auto-unseal seal (awskms)" in err
    assert "openbao.hcl" in err


def test_shamir_still_initializes_and_unseals_from_the_key_file(
    unseal, monkeypatch, tmp_path
):
    bao = _Bao("shamir")
    monkeypatch.setattr(unseal, "_api", bao)
    keyfile = tmp_path / "init.json"
    assert unseal._ensure_unsealed("http://bao", str(keyfile)) == 0
    assert ("PUT", "/v1/sys/unseal", {"key": "unseal-key"}) in bao.calls
    assert json.loads(keyfile.read_text())["unseal_keys"] == ["unseal-key"]


def test_a_fresh_install_verifies_openbao_tls(tmp_path, installer, monkeypatch):
    """28.4: the installer never writes verify_ssl: false, which would leave
    the OpenBAO token unprotected once OpenBAO moves behind https."""
    monkeypatch.setattr(installer, "server_token", lambda root: "app-token")
    path = tmp_path / "sysmanage-dev.yaml"
    path.write_text("{}\n")
    installer.update_config_with_vault(str(path), "the-key", "root-token")
    assert yaml.safe_load(path.read_text())["vault"]["verify_ssl"] is True


def test_update_vault_config_verifies_openbao_tls(tmp_path, monkeypatch):
    module = _load("update_vault_config", ROOT / "scripts" / "update_vault_config.py")
    path = tmp_path / "sysmanage.yaml"
    path.write_text("{}\n")
    real_exists = os.path.exists
    monkeypatch.setattr(
        module.os.path,
        "exists",
        lambda p: True if p == "/etc/sysmanage.yaml" else real_exists(p),
    )
    real_open = open

    def _open(name, *args, **kwargs):
        if name == "/etc/sysmanage.yaml":
            name = str(path)
        return real_open(name, *args, **kwargs)

    monkeypatch.setattr("builtins.open", _open)
    monkeypatch.setenv("VAULT_TOKEN", "t")
    module.main()
    assert yaml.safe_load(path.read_text())["vault"]["verify_ssl"] is True
