# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""28.28: a server never runs on a published jwt_secret, and the config
loader reads sysmanage-dev.yaml.example only in the explicit dev mode."""

import importlib
import logging
import secrets
from pathlib import Path
from unittest.mock import mock_open, patch

import pytest
import yaml

from backend.config import dev_mode
from backend.startup import jwt_secret_guard as guard

_ROOT = Path(__file__).resolve().parents[1]


def _jwt(path: Path) -> str:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["security"]["jwt_secret"]


def _shipped_configs():
    yield _ROOT / "sysmanage-dev.yaml.example"
    yield _ROOT / "sysmanage.yaml.example"
    yield from sorted((_ROOT / "installer").glob("*/sysmanage.yaml.example"))


@pytest.mark.parametrize("path", list(_shipped_configs()), ids=lambda p: p.parent.name)
def test_every_shipped_example_secret_is_refused(path):
    assert guard.is_published_jwt_secret(_jwt(path)), path


def test_container_default_config_secret_is_refused():
    text = (_ROOT / "container/server/config_init.py").read_text(encoding="utf-8")
    line = next(x for x in text.splitlines() if "jwt_secret:" in x)
    assert guard.is_published_jwt_secret(line.split(":", 1)[1].strip().strip('"'))


@pytest.mark.parametrize(
    "value", ["YOUR_JWT_SECRET", "I+Z74n/CFHser01E47pyrL91OuonEX9hNSvVFr/KLi4="]
)
def test_docs_and_older_defaults_are_refused(value):
    assert guard.is_published_jwt_secret(value)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_secret_is_not_this_guards_business(value):
    assert not guard.is_published_jwt_secret(value)


def test_a_generated_secret_is_accepted():
    assert not guard.is_published_jwt_secret(secrets.token_urlsafe(48))
    guard.enforce_unique_jwt_secret(secrets.token_urlsafe(48), "/etc/sysmanage.yaml")


def test_refuses_outside_dev_mode_with_numbered_fix(monkeypatch, capsys):
    monkeypatch.delenv(dev_mode.DEV_MODE_ENV, raising=False)
    value = _jwt(_ROOT / "sysmanage-dev.yaml.example")
    with pytest.raises(guard.PublishedJwtSecretError) as exc:
        guard.enforce_unique_jwt_secret(value, "/etc/sysmanage.yaml")
    message = str(exc.value)
    assert "refused to start" in message
    assert "not a bug in SysManage" in message
    assert "  1. " in message and "  2. Restart" in message
    assert "--config /etc/sysmanage.yaml --jwt-only" in message
    assert value not in message  # the secret itself is never echoed
    assert "refused to start" in capsys.readouterr().err


def test_dev_mode_only_warns(monkeypatch, caplog):
    monkeypatch.setenv(dev_mode.DEV_MODE_ENV, "1")
    with caplog.at_level(logging.WARNING, logger=guard.__name__):
        guard.enforce_unique_jwt_secret("CHANGE_ME_X", "sysmanage-dev.yaml.example")
    assert "published example value" in caplog.text


def test_fix_command_without_the_api_module(monkeypatch):
    monkeypatch.setitem(__import__("sys").modules, "backend.api.security", None)
    command = guard._fix_command("/etc/x.yaml")  # pylint: disable=protected-access
    assert command.endswith(
        "migrate-security-config.py --config /etc/x.yaml --jwt-only"
    )


def test_enforce_configured_reads_the_secret_in_force(monkeypatch):
    from backend.config import config  # pylint: disable=import-outside-toplevel

    monkeypatch.delenv(dev_mode.DEV_MODE_ENV, raising=False)
    monkeypatch.setitem(config.config, "security", {"jwt_secret": "CHANGE_ME"})
    with pytest.raises(guard.PublishedJwtSecretError):
        guard.enforce_configured_jwt_secret()
    monkeypatch.setitem(config.config, "security", {"jwt_secret": "x" * 40})
    guard.enforce_configured_jwt_secret()


@pytest.mark.parametrize(
    "value,expected",
    [("1", True), ("true", True), ("ON", True), ("0", False), ("", False)],
)
def test_dev_mode_switch(monkeypatch, value, expected):
    monkeypatch.setenv(dev_mode.DEV_MODE_ENV, value)
    assert dev_mode.dev_mode_enabled() is expected


def _exists(present):
    return lambda path: path in present


@pytest.mark.parametrize(
    "present,dev,expected",
    [
        (
            {"sysmanage-dev.yaml", "sysmanage-dev.yaml.example"},
            False,
            "sysmanage-dev.yaml",
        ),
        ({"sysmanage-dev.yaml.example"}, True, "sysmanage-dev.yaml.example"),
        ({"sysmanage-dev.yaml.example"}, False, "/etc/sysmanage.yaml"),
        (set(), True, "/etc/sysmanage.yaml"),
    ],
)
def test_fallback_resolution(monkeypatch, present, dev, expected):
    monkeypatch.setenv(dev_mode.DEV_MODE_ENV, "1" if dev else "0")
    with patch("backend.config.dev_mode.os.path.exists", side_effect=_exists(present)):
        assert dev_mode.resolve_fallback_config("/etc/sysmanage.yaml") == expected


_YAML = (
    "registry:\n  host: localhost\n  port: 5432\n  name: s\n  user: s\n"
    "  password: t\napi:\n  host: localhost\nwebui:\n  host: localhost\n"
    "security: {}\n"
)


def _reload_config(monkeypatch, present, dev):
    from backend.config import config as config_module  # noqa: PLC0415

    monkeypatch.delenv("SYSMANAGE_CONFIG_PATH", raising=False)
    monkeypatch.delenv("SYSMANAGE_CONFIG", raising=False)
    monkeypatch.setenv(dev_mode.DEV_MODE_ENV, "1" if dev else "0")
    with patch("os.path.exists", side_effect=_exists(present)), patch(
        "builtins.open", mock_open(read_data=_YAML)
    ):
        importlib.reload(config_module)
    return config_module


def test_loader_uses_the_example_only_in_dev_mode(monkeypatch):
    try:
        module = _reload_config(monkeypatch, {"sysmanage-dev.yaml.example"}, True)
        assert module.CONFIG_PATH == "sysmanage-dev.yaml.example"
    finally:
        monkeypatch.undo()
        importlib.reload(importlib.import_module("backend.config.config"))


def test_loader_refuses_the_example_outside_dev_mode(monkeypatch, capsys):
    try:
        with pytest.raises(SystemExit) as exc:
            _reload_config(monkeypatch, {"sysmanage-dev.yaml.example"}, False)
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "did not fall back to sysmanage-dev.yaml.example" in err
        assert "  1. " in err and "  3. Start" in err
    finally:
        monkeypatch.undo()
        importlib.reload(importlib.import_module("backend.config.config"))
