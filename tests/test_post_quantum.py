# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Refusing classical key exchange, and the move to it (28.18)."""

import importlib.util
import shutil
from pathlib import Path

import pytest
from fastapi import HTTPException

from backend.api import post_quantum_settings as api
from backend.services import airgap_paths, post_quantum

REPO = Path(__file__).resolve().parents[1]


def _render():
    spec = importlib.util.spec_from_file_location(
        "_render_nginx", REPO / "scripts" / "render_nginx_configs.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "text,library,capable",
    [
        ("built with OpenSSL 3.5.9 29 Sep 2026", "OpenSSL 3.5.9", True),
        ("built with OpenSSL 3.0.13 30 Jan 2024", "OpenSSL 3.0.13", False),
        (
            "built with OpenSSL 3.0.2 15 Mar 2022 (running with OpenSSL 3.5.1 1 Jul 2025)",
            "OpenSSL 3.5.1",
            True,
        ),
        ("built with LibreSSL 4.4.0", "LibreSSL 4.4.0", True),
        ("built with LibreSSL 4.2.1", "LibreSSL 4.2.1", False),
        ("built with OpenSSL 1.1.1w 11 Sep 2023", "OpenSSL 1.1.1", False),
    ],
)
def test_nginx_v_names_the_library_and_whether_it_can(text, library, capable):
    assert post_quantum.parse_nginx_v(text) == {"library": library, "capable": capable}


def test_the_flag_is_where_every_nginx_looks():
    """The server writes the file the platform's nginx include checks."""
    render = _render()
    systems = {
        "ubuntu": "Linux",
        "freebsd": "FreeBSD",
        "openbsd": "OpenBSD",
        "macos": "Darwin",
        "netbsd": "NetBSD",
        "windows": "Windows",
    }
    for platform, system in systems.items():
        root = airgap_paths.repo_root(system=system, environ={})
        expected = root.rsplit("/", 1)[0] + "/tls/post-quantum-required"
        assert render.pq_flag(platform) == expected, platform


def test_the_flag_follows_the_setting(tmp_path):
    flag = tmp_path / "tls" / "post-quantum-required"
    post_quantum.write_flag(True, str(flag))
    assert flag.exists()
    post_quantum.write_flag(False, str(flag))
    assert not flag.exists()
    post_quantum.write_flag(False, str(flag))  # already gone: fine


def _summary(
    post=3,
    classical=0,
    unknown=0,
    capable=True,
    required=False,
    fips=False,
    override=False,
):
    return {
        "required": required,
        "hosts": {
            "post_quantum": post,
            "classical": classical,
            "unknown": unknown,
            "not_ready": [{"id": "1", "fqdn": "old.lab", "tls_status": "classical"}][
                :classical
            ],
        },
        "server_tls_library": "OpenSSL 3.0.13" if capable is False else "OpenSSL 3.5.9",
        "server_capable": capable,
        "server_fips": fips,
        "server_fips_override": fips and override,
        "left_out": [],
    }


@pytest.fixture
def admin(monkeypatch):
    calls = []
    monkeypatch.setattr(api, "_admin", lambda _user: True)
    monkeypatch.setattr(
        post_quantum, "set_required", lambda on, left=None: calls.append((on, left))
    )
    return calls


def _refusal(monkeypatch, summary, force=False):
    monkeypatch.setattr(post_quantum, "summary", lambda: summary)
    with pytest.raises(HTTPException) as caught:
        api.require_post_quantum(api.RequireRequest(force=force), user="admin@x")
    return caught.value


def test_not_on_a_server_whose_nginx_cannot(monkeypatch, admin):
    error = _refusal(monkeypatch, _summary(capable=False))
    assert error.status_code == 409 and error.detail["code"] == "server_not_capable"
    assert not admin


def test_not_on_a_server_in_fips_mode(monkeypatch, admin):
    """FIPS and post-quantum exclude each other until validated modules have
    ML-KEM: even with every host ready and force, the switch stays off."""
    error = _refusal(monkeypatch, _summary(fips=True), force=True)
    assert error.status_code == 409 and error.detail["code"] == "server_fips"
    assert not admin


def test_the_fips_refusal_says_how_to_allow_it_anyway(monkeypatch, admin):
    error = _refusal(monkeypatch, _summary(fips=True), force=True)
    assert "security.post_quantum_in_fips" in error.detail["message"]


def test_a_fips_server_with_the_override_can_require_it(monkeypatch, admin):
    """sysmanage.yaml's security.post_quantum_in_fips: the operator's call."""
    monkeypatch.setattr(
        post_quantum, "summary", lambda: _summary(fips=True, override=True)
    )
    api.require_post_quantum(api.RequireRequest(), user="admin@x")
    assert admin == [(True, [])]


@pytest.mark.parametrize(
    "fips, allowed, warned",
    [(True, True, True), (True, False, False), (False, True, False)],
)
def test_the_override_is_warned_about_at_start(monkeypatch, fips, allowed, warned):
    messages = []
    monkeypatch.setattr(post_quantum, "server_fips", lambda: fips)
    monkeypatch.setattr(post_quantum, "fips_override_allowed", lambda: allowed)
    log = type("Log", (), {"warning": lambda self, m, *a: messages.append(m)})()
    assert post_quantum.warn_if_fips_override(log) is warned
    assert bool(messages) is warned
    if warned:
        assert "outside the FIPS boundary" in messages[0]


@pytest.mark.parametrize(
    "security, expected",
    [({"post_quantum_in_fips": True}, True), ({}, False), (None, False)],
)
def test_the_override_comes_from_sysmanage_yaml(monkeypatch, security, expected):
    from backend.config import config as config_module

    monkeypatch.setitem(config_module.config, "security", security)
    assert config_module.is_post_quantum_in_fips_allowed() is expected


@pytest.mark.parametrize(
    "content, expected", [("1\n", True), ("0\n", False), (None, False)]
)
def test_server_fips_reads_the_kernel_flag(tmp_path, content, expected):
    path = tmp_path / "fips_enabled"
    if content is not None:
        path.write_text(content)
    assert post_quantum.server_fips(str(path), system="Linux") is expected


def test_not_before_any_host_has_connected_post_quantum(monkeypatch, admin):
    error = _refusal(monkeypatch, _summary(post=0, capable=None))
    assert error.detail["code"] == "no_post_quantum_host"


def test_hosts_not_ready_need_confirmation_and_are_listed(monkeypatch, admin):
    error = _refusal(monkeypatch, _summary(classical=1, unknown=1))
    assert error.detail["code"] == "hosts_not_ready" and error.detail["count"] == 2
    assert not admin
    api.require_post_quantum(api.RequireRequest(force=True), user="admin@x")
    assert admin == [
        (True, [{"id": "1", "fqdn": "old.lab", "tls_status": "classical"}])
    ]


def test_old_restate_clients_need_confirmation_too(monkeypatch, admin):
    """Hosts whose restate is older than 5.3.0.3 would have their backups
    refused by a proxy that requires post-quantum (restate 5.3.0.0)."""
    summary = _summary()
    summary["hosts"]["restate_classical"] = 2
    error = _refusal(monkeypatch, summary)
    assert error.detail["code"] == "hosts_not_ready" and error.detail["count"] == 2
    assert "restate" in error.detail["message"]
    assert not admin


def test_everything_ready_turns_it_on(monkeypatch, admin):
    monkeypatch.setattr(post_quantum, "summary", _summary)
    api.require_post_quantum(api.RequireRequest(), user="admin@x")
    assert admin == [(True, [])]


def test_only_an_administrator(monkeypatch):
    monkeypatch.setattr(api, "_admin", lambda _user: False)
    for call in (
        lambda: api.require_post_quantum(api.RequireRequest(), user="u@x"),
        lambda: api.allow_classical(user="u@x"),
    ):
        with pytest.raises(HTTPException) as caught:
            call()
        assert caught.value.status_code == 403


def test_a_flag_that_cannot_be_written_is_an_error_not_a_silent_setting(monkeypatch):
    monkeypatch.setattr(api, "_admin", lambda _user: True)

    def fail(_on, _left=None):
        raise PermissionError("read-only")

    monkeypatch.setattr(post_quantum, "set_required", fail)
    with pytest.raises(HTTPException) as caught:
        api.allow_classical(user="admin@x")
    assert caught.value.detail["code"] == "flag_not_written"


def test_the_nginx_gate_and_the_api_agree_on_the_paths():
    """nginx refuses /require from a classical browser and never /allow; it
    refuses the agent's paths, including the probe the agent makes first."""
    snippet = "\n".join(_render().PQ_SNIPPET)
    assert "security/post-quantum/require" in snippet
    assert "/allow" not in snippet
    routes = {route.path for route in api.router.routes}
    assert {"/security/post-quantum/require", "/security/post-quantum/allow"} <= routes
    assert "api/agent/" in snippet  # /api/agent/server-identity is the probe


def test_the_fleet_counts_recent_approved_hosts_only(monkeypatch):
    import uuid  # pylint: disable=import-outside-toplevel
    from datetime import datetime, timedelta  # pylint: disable=import-outside-toplevel

    from sqlalchemy import create_engine  # pylint: disable=import-outside-toplevel
    from sqlalchemy.orm import sessionmaker  # pylint: disable=import-outside-toplevel

    from backend.persistence import models  # pylint: disable=import-outside-toplevel

    engine = create_engine("sqlite://")
    models.Host.__table__.create(engine)
    now = datetime(2026, 12, 6, 12, 0)
    rows = [
        ("pq.lab", "approved", now, "X25519MLKEM768"),
        ("old.lab", "approved", now, "X25519"),
        ("silent.lab", "approved", now, None),
        ("dead.lab", "approved", now - timedelta(days=30), "X25519"),
        ("new.lab", "pending", now, "X25519"),
        ("fips.lab", "approved", now, "secp384r1"),
    ]
    session = sessionmaker(bind=engine)()
    for fqdn, approval, seen, group in rows:
        session.add(
            models.Host(
                id=uuid.uuid4(),
                fqdn=fqdn,
                approval_status=approval,
                last_access=seen,
                tls_group=group,
                active=True,
                fips_enabled=fqdn == "fips.lab",
            )
        )
    session.commit()
    monkeypatch.setattr(
        post_quantum,
        "iter_host_databases",
        lambda: iter([("bootstrap", None, session)]),
    )
    fleet = post_quantum.fleet(now)
    assert (fleet["post_quantum"], fleet["classical"], fleet["unknown"]) == (1, 2, 1)
    assert [row["fqdn"] for row in fleet["not_ready"]] == [
        "fips.lab",
        "old.lab",
        "silent.lab",
    ]
    # Classical because of FIPS mode, which an agent upgrade does not change.
    assert fleet["fips"] == 1
    assert [row["fips"] for row in fleet["not_ready"]] == [True, False, False]
    engine.dispose()


def test_a_refused_agent_goes_to_the_server_without_its_query_string():
    """The server records the refusal; a token in a WebSocket URL is dropped."""
    snippet = "\n".join(_render().PQ_SNIPPET)
    assert "rewrite ^ /api/agent/pq-refused?path=$uri? last;" in snippet
    assert 'return 426 "This server requires post-quantum' not in snippet


@pytest.mark.parametrize("platform", ["windows", "openbsd"])
def test_windows_and_openbsd_write_the_snippet_too(platform):
    """No package post-install script runs there, so the scripts that do run
    as administrator carry it -- and match the generator."""
    render = _render()
    script = render.PQ_SCRIPTS[platform].read_text(encoding="utf-8")
    assert render.pq_block(platform, "") in script
    assert render.inject_pq(platform, check=True) == ""
    flag = render.pq_flag(platform)
    assert flag in script
    assert "post-quantum-required" in flag


def test_the_openbsd_function_prints_exactly_the_snippet(tmp_path):
    import subprocess  # pylint: disable=import-outside-toplevel

    render = _render()
    script = tmp_path / "pq.sh"
    script.write_text(render.pq_block("openbsd", "") + "sysmanage_pq_snippet\n")
    printed = subprocess.run(  # nosec B603 B607
        ["sh", str(script)], capture_output=True, text=True, check=True
    ).stdout
    expected = [
        line.replace("@PQ_FLAG@", render.pq_flag("openbsd"))
        for line in render.PQ_SNIPPET
    ]
    assert printed.splitlines() == expected


@pytest.mark.skipif(not shutil.which("pwsh"), reason="needs PowerShell")
def test_the_windows_array_holds_exactly_the_snippet(tmp_path):
    import subprocess  # pylint: disable=import-outside-toplevel

    render = _render()
    script = tmp_path / "pq.ps1"
    script.write_text(
        render.pq_block("windows", "") + "$PqSnippetLines | ForEach-Object { $_ }\n"
    )
    printed = subprocess.run(  # nosec B603 B607
        ["pwsh", "-NoProfile", "-File", str(script)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    expected = [
        line.replace("@PQ_FLAG@", render.pq_flag("windows"))
        for line in render.PQ_SNIPPET
    ]
    assert printed.splitlines() == expected
