# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""ROADMAP 28.4: no fallback to unverified TLS.  The sites that keep an
unverified handshake on purpose stay where their justification says they
are, and the lab tools that write an agent config verify the server unless
the operator passes --insecure."""

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import yaml

from backend.security import agent_mtls

ROOT = Path(__file__).resolve().parents[1]


def _load(name, path):
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


def test_the_spki_self_probe_only_ever_targets_loopback(monkeypatch):
    """_probe_tls_spki reads our own nginx without verifying it: the target
    must stay loopback with the public name as SNI."""
    monkeypatch.setattr(
        "backend.config.public_url.build_public_base_url",
        lambda *_args, **_kwargs: "https://console.example.com:8443",
    )
    assert agent_mtls._probe_target() == (  # pylint: disable=protected-access
        "127.0.0.1",
        8443,
        "console.example.com",
    )


def _vm_args(insecure):
    return SimpleNamespace(
        agent_server="",
        agent_https=False,
        server="https://sysmanage.example.com",
        time_service="chrony",
        enrollment_token="",
        box="bento/ubuntu-24.04",
        agent_src=Path("/nonexistent/agent"),
        insecure=insecure,
    )


def _agent_yaml(provision):
    body = provision.split("<<'YAML'\n", 1)[1].split("\nYAML", 1)[0]
    return yaml.safe_load(body)


def test_the_clock_skew_vm_verifies_the_server_unless_insecure(tmp_path):
    module = _load("clock_skew_vm_test", ROOT / "scripts" / "clock_skew_vm_test.py")
    module.write_vm(tmp_path, _vm_args(insecure=False), "skew-vm")
    config = _agent_yaml((tmp_path / "provision.sh").read_text())
    assert config["server"]["verify_ssl"] is True
    module.write_vm(tmp_path, _vm_args(insecure=True), "skew-vm")
    config = _agent_yaml((tmp_path / "provision.sh").read_text())
    assert config["server"]["verify_ssl"] is False


def test_the_clock_skew_host_config_has_no_fixed_unverified_tls():
    module = _load("clock_skew_host_test", ROOT / "scripts" / "clock_skew_host_test.py")
    assert "verify_ssl: false" not in module.CONFIG
    assert "verify_ssl: {verify}" in module.CONFIG
