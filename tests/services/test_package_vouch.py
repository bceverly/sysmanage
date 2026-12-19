# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's signed SHA-256 of a package a host installs as root (ROADMAP
28.3, Bryan's decision 2026-12-18): read from the publisher, newest release
only, never from the agent; refused rather than sent unsigned."""

import contextlib
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest
from fastapi import HTTPException

from backend.api import agent_package_vouch as api
from backend.services import package_vouch as vouch

V = "5.4.0.1"
REL = vouch.RESTATE_RELEASES
REPO = vouch.AGENT_REPOSITORY
FREEBSD = f"restate-{V}-freebsd-15.1-amd64.pkg"
PROXY = f"restate-proxy-{V}-debian13-amd64.deb"


def _sha(name):
    return hashlib.sha256(name.encode()).hexdigest()


SUMS = (f"{_sha(FREEBSD)}  ./{FREEBSD}\n{_sha(PROXY)} *{PROXY}\n"
        "not a line\n" f"{_sha('x')}  ./sub/evil.pkg\n")  # fmt: skip


class Publisher:
    """``get`` over a fixed set of URLs; records what was asked."""

    def __init__(self, files=None):
        self.asked = []
        self.files = files if files is not None else {
            f"{REL}/latest": (f"{REL}/tag/v{V}", b""),
            f"{REL}/download/v{V}/SHA256SUMS": (None, SUMS.encode()),
            f"{REPO}/freebsd/latest.txt": (None, b"3.15.0.40\n"),
            f"{REPO}/freebsd/packages/3.15.0.40/sysmanage-agent-3.15.0.40-freebsd14.pkg"
            ".sha256": (None, f"{'a' * 64}  x\n".encode()),
            f"{REPO}/openbsd/packages/3.15.0.40/8.0/arm64/sysmanage-agent-3.15.0.40p0.tgz"
            ".sha256": (None, f"{'b' * 64}\n".encode()),
            f"{REPO}/openbsd/latest.txt": (None, b"3.15.0.40"),
        }  # fmt: skip

    def __call__(self, url, _limit):
        self.asked.append(url)
        if url not in self.files:
            request = httpx.Request("GET", url)
            raise httpx.HTTPStatusError(
                "404", request=request, response=httpx.Response(404, request=request)
            )
        final, body = self.files[url]
        return final or url, body


@pytest.fixture(autouse=True)
def _fresh():
    vouch.clear_cache()
    with patch.object(vouch, "_air_gapped", return_value=False):
        yield
    vouch.clear_cache()


def test_restate_hashes_come_from_the_latest_releases_sums():
    got = vouch.hashes("restate", [FREEBSD, PROXY], get=Publisher())
    assert got == (V, {FREEBSD: _sha(FREEBSD), PROXY: _sha(PROXY)})


def test_a_file_not_in_the_latest_release_is_refused():
    with pytest.raises(vouch.VouchRefused) as refused:
        vouch.hashes(
            "restate", ["restate-5.3.0.0-freebsd-15.1-amd64.pkg"], get=Publisher()
        )
    assert refused.value.status == 404 and refused.value.code == "not_in_latest_release"


def test_the_agent_hash_is_the_channels_latest_with_its_folder():
    publisher = Publisher()
    got = vouch.hashes("agent", ["8.0/arm64/sysmanage-agent-3.15.0.40p0.tgz"], "openbsd",
                       get=publisher)  # fmt: skip
    assert got == ("3.15.0.40", {"sysmanage-agent-3.15.0.40p0.tgz": "b" * 64})
    assert publisher.asked[0] == f"{REPO}/openbsd/latest.txt"


def test_an_agent_asset_of_an_older_version_is_not_published_for_the_latest():
    with pytest.raises(vouch.VouchRefused) as refused:
        vouch.hashes("agent", ["sysmanage-agent-3.15.0.30-freebsd14.pkg"], "freebsd",
                     get=Publisher())  # fmt: skip
    assert refused.value.status == 404


@pytest.mark.parametrize("kind,names,channel,code", [
    ("restate", [], None, "bad_names"),
    ("restate", ["../restate.pkg"], None, "bad_names"),
    ("restate", ["evil.pkg"], None, "bad_names"),
    ("restate", [FREEBSD] * 2, None, "bad_names"),
    ("restate", [FREEBSD] * 5, None, "bad_names"),
    ("restate", [FREEBSD], "freebsd", "bad_names"),
    ("agent", ["sysmanage-agent-1.pkg"], None, "bad_channel"),
    ("agent", ["sysmanage-agent-1.pkg"], "../x", "bad_channel"),
    ("agent", ["../../x/sysmanage-agent-1.pkg"], "freebsd", "bad_names"),
    ("agent", ["https://evil/sysmanage-agent-1.pkg"], "freebsd", "bad_names"),
    ("agent", ["sysmanage-agent-1..pkg/.."], "freebsd", "bad_names"),
    ("other", ["x"], None, "bad_kind"),
])  # fmt: skip
def test_bad_requests_ask_the_publisher_nothing(kind, names, channel, code):
    publisher = Publisher()
    with pytest.raises(vouch.VouchRefused) as refused:
        vouch.hashes(kind, names, channel, get=publisher)
    assert refused.value.code == code and not publisher.asked


def test_an_unreachable_publisher_is_a_502():
    def down(url, _limit):
        raise httpx.ConnectError("no route", request=httpx.Request("GET", url))

    with pytest.raises(vouch.VouchRefused) as refused:
        vouch.hashes("restate", [FREEBSD], get=down)
    assert refused.value.status == 502


def test_a_release_page_that_names_no_tag_is_refused():
    publisher = Publisher({f"{REL}/latest": (f"{REL}", b"")})
    with pytest.raises(vouch.VouchRefused):
        vouch.hashes("restate", [FREEBSD], get=publisher)


def test_answers_are_cached():
    publisher = Publisher()
    vouch.hashes("restate", [FREEBSD], get=publisher)
    vouch.hashes("restate", [PROXY], get=publisher)
    assert len(publisher.asked) == 2


def test_only_https_is_fetched():
    with pytest.raises(ValueError):
        vouch._get("http://repo.example/x", 10)  # pylint: disable=protected-access


@pytest.mark.parametrize("asset", [
    "sysmanage-agent-3.15.0.40-windows-x64.msi",
    "sysmanage-agent-3.15.0.40-macos.pkg",
    "sysmanage-agent-3.15.0.40.pkg",
    "sysmanage-agent-3.15.0.40-freebsd14-aarch64.pkg",
    "sysmanage-agent-3.15.0.40-netbsd11.tgz",
    "sysmanage-agent-3.15.0.40-alpine320-x86_64.apk",
    "8.0/sysmanage-agent-3.15.0.40p0.tgz",
    "8.0/arm64/sysmanage-agent-3.15.0.40p0.tgz",
])  # fmt: skip
def test_a_published_asset_name_is_rebuilt_from_the_servers_own_values(asset):
    assert vouch.agent_asset(asset, "3.15.0.40") == asset


@pytest.mark.parametrize("asset,status", [
    ("sysmanage-agent-3.15.0.40-evil.pkg", 422),
    ("sysmanage-agent-3.15.0.40-freebsd14.zip", 422),
    ("sysmanage-agent-3.15.0.40x1.pkg", 422),
    ("9.9.9/sysmanage-agent-3.15.0.40p0.tgz", 422),
    ("8.0/sparc/sysmanage-agent-3.15.0.40p0.tgz", 422),
    ("8.0/arm64/x/sysmanage-agent-3.15.0.40p0.tgz", 422),
    ("sysmanage-agent-3.15.0.39-freebsd14.pkg", 404),
])  # fmt: skip
def test_an_asset_name_outside_the_published_layout_is_refused(asset, status):
    with pytest.raises(vouch.VouchRefused) as refused:
        vouch.agent_asset(asset, "3.15.0.40")
    assert refused.value.status == status


def test_an_unknown_channel_is_refused_before_any_fetch():
    publisher = Publisher()
    with pytest.raises(vouch.VouchRefused) as refused:
        vouch.hashes("agent", ["sysmanage-agent-1.pkg"], "solaris", get=publisher)
    assert refused.value.code == "bad_channel" and not publisher.asked


class _Stream:
    """``httpx.stream`` over fixed answers: ``{url: (status, location, body)}``."""

    def __init__(self, answers):
        self.answers = answers
        self.asked = []

    def __call__(self, _method, url, **kwargs):
        assert kwargs["follow_redirects"] is False
        self.asked.append(url)
        status, location, body = self.answers[url]
        headers = {"location": location} if location else {}
        request = httpx.Request("GET", url)
        return contextlib.nullcontext(
            httpx.Response(status, headers=headers, content=body, request=request)
        )


def test_a_redirect_to_a_publisher_host_is_followed():
    start = f"{REL}/download/v{V}/SHA256SUMS"
    asset = "https://release-assets.githubusercontent.com/x/SHA256SUMS"
    stream = _Stream({start: (302, asset, b""), asset: (200, None, b"sums")})
    with patch.object(vouch.httpx, "stream", stream):
        assert vouch._get(start, 100) == (
            asset,
            b"sums",
        )  # pylint: disable=protected-access
    assert stream.asked == [start, asset]


@pytest.mark.parametrize("location", [
    "https://evil.example/SHA256SUMS",
    "http://github.com/x",
    "https://github.com.evil.example/x",
])  # fmt: skip
def test_a_redirect_off_the_publisher_hosts_is_refused(location):
    start = f"{REL}/latest"
    stream = _Stream({start: (302, location, b"")})
    with patch.object(vouch.httpx, "stream", stream):
        with pytest.raises(ValueError):
            vouch._get(start, 100)  # pylint: disable=protected-access
    assert stream.asked == [start]


def test_endless_redirects_are_refused():
    start = f"{REPO}/freebsd/latest.txt"
    stream = _Stream({start: (302, start, b"")})
    with patch.object(vouch.httpx, "stream", stream):
        with pytest.raises(ValueError):
            vouch._get(start, 100)  # pylint: disable=protected-access
    assert len(stream.asked) == vouch.MAX_REDIRECTS + 1


def test_a_body_over_the_limit_is_refused():
    start = f"{REPO}/freebsd/latest.txt"
    stream = _Stream({start: (200, None, b"x" * 101)})
    with patch.object(vouch.httpx, "stream", stream):
        with pytest.raises(ValueError):
            vouch._get(start, 100)  # pylint: disable=protected-access


def test_a_host_off_the_list_is_never_fetched():
    with pytest.raises(ValueError):
        vouch._get("https://evil.example/x", 10)  # pylint: disable=protected-access


def test_the_parser_takes_only_plain_names():
    assert vouch.parse_sums(SUMS) == {FREEBSD: _sha(FREEBSD), PROXY: _sha(PROXY)}


# ------------------------------------------------------------------ the route


def _call(payload, signed=True):
    def sign(envelope, host_id):
        out = json.loads(json.dumps(envelope))
        if signed:
            out["signature"] = {"host_id": str(host_id)}
        return out

    with patch.object(api, "_authenticated_host_id", return_value="h1"), patch.object(
        api, "_verify_host"
    ), patch.object(api, "_host_session", side_effect=lambda h, db: db), patch.object(
        api.command_keys, "sign_envelope", side_effect=sign
    ), patch.object(
        vouch, "_get", Publisher()
    ):
        return api.agent_package_hashes(
            request=SimpleNamespace(), payload=api.HashRequest(**payload),
            authorization="Bearer t", x_host_token="x", db=object(),
        )  # fmt: skip


def test_the_route_answers_a_signed_package_hashes_command():
    response = _call({"host_id": "h1", "kind": "restate", "names": [FREEBSD]})
    body = json.loads(response.body)
    data = body["envelope"]["data"]
    assert data["command_type"] == "package_hashes"
    assert data["parameters"] == {"kind": "restate", "version": V,
                                  "package_sha256": {FREEBSD: _sha(FREEBSD)}}  # fmt: skip
    assert body["envelope"]["signature"] == {"host_id": "h1"}
    assert response.headers["cache-control"] == "no-store"


def test_the_route_refuses_rather_than_send_it_unsigned():
    with pytest.raises(HTTPException) as refused:
        _call({"host_id": "h1", "kind": "restate", "names": [FREEBSD]}, signed=False)
    assert refused.value.status_code == 503 and refused.value.detail == "cannot_sign"


def test_the_route_passes_the_publishers_refusal_on():
    with pytest.raises(HTTPException) as refused:
        _call({"host_id": "h1", "kind": "restate", "names": ["restate-0.0.1.pkg"]})
    assert refused.value.status_code == 404


def test_the_route_checks_the_hosts_tokens_first():
    with patch.object(api, "_authenticated_host_id",
                      side_effect=HTTPException(status_code=401)), patch.object(
        vouch, "hashes", side_effect=AssertionError("must not ask")
    ):  # fmt: skip
        with pytest.raises(HTTPException) as refused:
            api.agent_package_hashes(
                request=SimpleNamespace(),
                payload=api.HashRequest(host_id="h1", kind="restate", names=[FREEBSD]),
                authorization=None, x_host_token=None, db=object(),
            )  # fmt: skip
    assert refused.value.status_code == 401


# ------------------------------------------------------- an air-gapped server


def _airgap_repo(tmp_path):
    from backend.services import airgap_tools  # noqa: PLC0415

    repo = tmp_path / "airgap-repo"
    repo.mkdir()
    dest = tmp_path / "airgap-tools" / "freebsd" / "14"
    dest.mkdir(parents=True)
    files = [
        {"name": "sysmanage-agent-3.15.0.40-freebsd14.pkg", "sha256": "C" * 64},
        {"name": FREEBSD, "sha256": _sha(FREEBSD)},
        {"name": "dropped.pkg", "sha256": "d" * 64},
    ]
    kept = ["sysmanage-agent-3.15.0.40-freebsd14.pkg", FREEBSD]
    airgap_tools.write_verified_sums(str(dest), files, kept)
    return str(repo)


def test_an_airgapped_server_vouches_from_its_verified_tools_repository(tmp_path):
    repo = _airgap_repo(tmp_path)
    assert vouch.airgap_hashes(
        ["sysmanage-agent-3.15.0.40-freebsd14.pkg", FREEBSD], repo
    ) == (
        "airgap",
        {"sysmanage-agent-3.15.0.40-freebsd14.pkg": "c" * 64, FREEBSD: _sha(FREEBSD)},
    )
    with pytest.raises(vouch.VouchRefused) as refused:
        vouch.airgap_hashes(["dropped.pkg"], repo)
    assert refused.value.code == "not_in_airgap_repository"


def test_an_airgapped_server_asks_no_publisher(tmp_path):
    repo = _airgap_repo(tmp_path)

    def nothing(url, _limit):
        raise AssertionError(f"fetched {url}")

    with patch.object(vouch, "_air_gapped", return_value=True), patch(
        "backend.services.airgap_paths.repo_root", return_value=repo
    ):
        got = vouch.hashes("agent", ["sysmanage-agent-3.15.0.40-freebsd14.pkg"], "freebsd",
                           get=nothing)  # fmt: skip
    assert got[1] == {"sysmanage-agent-3.15.0.40-freebsd14.pkg": "c" * 64}


def test_an_unreadable_sums_file_is_ignored(tmp_path):
    from backend.services import airgap_tools  # noqa: PLC0415

    repo = _airgap_repo(tmp_path)
    bad = tmp_path / "airgap-tools" / "alpine" / "3.24"
    bad.mkdir(parents=True)
    (bad / airgap_tools.VERIFIED_SUMS).write_text("not json", encoding="utf-8")
    assert FREEBSD in airgap_tools.verified_sums(repo)
