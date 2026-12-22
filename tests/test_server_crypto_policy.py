# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""ML-KEM for the server's own connections under a crypto policy (28.18).

Rocky 9.9's python3.12 links OpenSSL 3.5.9, but its DEFAULT policy offers no
ML-KEM group, so the server's outbound connections stayed classical (lab,
2026-12-22).  backend/startup/crypto_policy.py is the server's port of the
agent's src/sysmanage_agent/crypto_policy.py.
"""

import os
from pathlib import Path

import pytest

from backend.startup import crypto_policy

RHEL9 = (
    "CipherString = @SECLEVEL=2:kEECDH:kRSA\n"
    "Groups = *X25519:secp256r1:X448:secp521r1:secp384r1:ffdhe2048\n"
    "MinProtocol = TLSv1.2\n"
)
FEDORA = "Groups = *?X25519MLKEM768:?x25519_mlkem768/*X25519:secp256r1\n"


@pytest.fixture
def host(tmp_path, monkeypatch):
    policy = tmp_path / "opensslcnf.config"
    policy.write_text(RHEL9)
    system = tmp_path / "openssl.cnf"
    system.write_text(
        "openssl_conf = default_modules\n[ crypto_policy ]\n.include = " f"{policy}\n"
    )
    monkeypatch.setattr(crypto_policy, "_fips", lambda: False)
    monkeypatch.setattr(crypto_policy.sys, "platform", "linux")
    return policy, system, tmp_path


def _environ(tmp_path, **extra):
    environ = {
        "SYSMANAGE_DB_DIR": str(tmp_path / "db"),
        "SYSMANAGE_CONFIG": str(tmp_path / "sysmanage.yaml"),
    }
    environ.update(extra)
    return environ


def _apply(host, environ=None):
    policy, system, tmp_path = host
    environ = _environ(tmp_path) if environ is None else environ
    execs = []
    result = crypto_policy.apply(
        environ, str(policy), (str(system),), reexec=lambda env: execs.append(dict(env))
    )
    if result == "augmented":
        assert execs and execs[0]["OPENSSL_CONF"] == environ["OPENSSL_CONF"]
    else:
        assert not execs
    return result, environ


def test_ml_kem_is_put_first_and_everything_else_is_kept(host):
    result, environ = _apply(host)
    assert result == "augmented"
    own = environ["OPENSSL_CONF"]
    assert own.startswith(str(host[2] / "db" / "crypto-policy"))
    config = Path(own).read_text(encoding="utf-8")
    own_policy = own.replace("openssl.cnf", "opensslcnf.config")
    assert own_policy in config and str(host[0]) not in config
    text = Path(own_policy).read_text(encoding="utf-8")
    assert "Groups = *?X25519MLKEM768/*X25519:secp256r1" in text
    assert "CipherString = @SECLEVEL=2:kEECDH:kRSA" in text
    assert "MinProtocol = TLSv1.2" in text


def test_a_policy_that_already_offers_ml_kem_is_left_alone(host):
    host[0].write_text(FEDORA)
    assert _apply(host)[0] == "already-post-quantum"


def test_fips_mode_keeps_the_policy(host, monkeypatch):
    monkeypatch.setattr(crypto_policy, "_fips", lambda: True)
    result, environ = _apply(host)
    assert result == "fips" and "OPENSSL_CONF" not in environ


def test_fips_mode_with_the_override_still_adds_ml_kem(host, monkeypatch):
    monkeypatch.setattr(crypto_policy, "_fips", lambda: True)
    (host[2] / "sysmanage.yaml").write_text(
        "database:\n  host: x\nsecurity:\n  post_quantum_in_fips: true\n"
    )
    result, environ = _apply(host)
    assert result == "augmented" and "OPENSSL_CONF" in environ
    assert crypto_policy.apply(dict(environ)) == "fips-override"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("security:\n  post_quantum_in_fips: true\n", True),
        ("security:\n  post_quantum_in_fips: yes  # we accept it\n", True),
        ("security:\n  other: 1\n  post_quantum_in_fips: 'true'\n", True),
        ("security:\n  post_quantum_in_fips: false\n", False),
        ("server:\n  post_quantum_in_fips: true\n", False),
        ("post_quantum_in_fips: true\n", False),
        ("security:\n  # post_quantum_in_fips: true\n", False),
        ("", False),
    ],
)
def test_the_override_is_read_from_the_security_block(tmp_path, text, expected):
    config = tmp_path / "sysmanage.yaml"
    config.write_text(text)
    assert crypto_policy.fips_override(str(config)) is expected


def test_the_config_path_is_the_one_the_server_reads():
    assert (
        crypto_policy.server_config_path(
            {"SYSMANAGE_CONFIG_PATH": "/a", "SYSMANAGE_CONFIG": "/b"}
        )
        == "/a"
    )
    assert crypto_policy.server_config_path({"SYSMANAGE_CONFIG": "/b"}) == "/b"
    assert crypto_policy.server_config_path({}) == "/etc/sysmanage.yaml"


def test_an_operator_config_wins(host):
    environ = _environ(host[2], OPENSSL_CONF="/etc/mine.cnf")
    result, environ = _apply(host, environ)
    assert result == "operator-config" and environ["OPENSSL_CONF"] == "/etc/mine.cnf"


def test_no_policy_or_an_unknown_layout_changes_nothing(host, tmp_path):
    _policy, system, _tmp = host
    assert (
        crypto_policy.apply(_environ(tmp_path), str(tmp_path / "none"), (str(system),))
        == "no-policy"
    )
    system.write_text("openssl_conf = something_else\n")
    assert _apply(host)[0] == "unrecognized-config"


def test_other_systems_are_left_alone(host, monkeypatch):
    monkeypatch.setattr(crypto_policy.sys, "platform", "darwin")
    assert _apply(host)[0] == "not-linux"


def test_the_reexecuted_server_keeps_it_for_its_workers(host):
    """Workers are spawned interpreters: they must read the same
    configuration, so OPENSSL_CONF stays; only the marker goes."""
    _result, environ = _apply(host)
    again = dict(environ)
    assert crypto_policy.apply(again) == "augmented"
    assert again["OPENSSL_CONF"] == environ["OPENSSL_CONF"]
    assert crypto_policy.MARKER not in again
    # A worker (marker gone, OPENSSL_CONF set) does not re-execute.
    assert crypto_policy.apply(dict(again)) in ("operator-config", "not-linux")


def test_an_unwritable_state_dir_falls_back_to_a_private_temp_dir(host, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    result, environ = _apply(host, _environ(tmp_path, SYSMANAGE_DB_DIR=str(blocker)))
    assert result == "augmented"
    assert "sysmanage-tls-" in environ["OPENSSL_CONF"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes only")
def test_the_written_config_is_owner_only_even_over_an_older_wider_file(tmp_path):
    target = tmp_path / "openssl.cnf"
    (tmp_path / "openssl.cnf.new").write_text("old", encoding="utf-8")
    # codeql[py/overly-permissive-file] a test fixture in a pytest temp dir
    os.chmod(tmp_path / "openssl.cnf.new", 0o644)
    crypto_policy._write(  # pylint: disable=protected-access
        str(target), "groups = x\n"
    )
    assert target.read_text(encoding="utf-8") == "groups = x\n"
    assert target.stat().st_mode & 0o777 == 0o600


def test_main_applies_it_before_anything_else():
    text = (Path(__file__).resolve().parents[1] / "backend" / "main.py").read_text(
        encoding="utf-8"
    )
    head = text[: text.index("import uvicorn")]
    assert head.index("crypto_policy.apply()") < head.index(
        "from backend.startup import worker_supervisor"
    )
