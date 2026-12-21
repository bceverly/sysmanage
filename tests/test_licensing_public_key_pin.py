# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The license-signing public key is pinned, not trusted on first use
(ROADMAP 28.14, 2026-12-20; backend/licensing/public_key.py _PINNED_KEYS)."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from backend.licensing import public_key

# license.sysmanage.org's /v1/public-key answer on 2026-12-20 (a public key).
LIVE_KEY = """-----BEGIN PUBLIC KEY-----
MIGbMBAGByqGSM49AgEGBSuBBAAjA4GGAAQAQKtlSay/6TBQ3hnZmM4DwUoZQOZC
Co3WOfWimMu6bYaR79JGOYJNXAcSncTHU5WtlPsXyB4LwAPEP0YJb3jJVdwBJqb8
ScHOwMqDFENnWDmFkVDqD85N+zhNNzCZl+srVNyG6+cyMu3KqQYBzH9PPQZR24hw
SpjayCrselVHl10nE1s=
-----END PUBLIC KEY-----
"""


def _other_key() -> str:
    return (
        ec.generate_private_key(ec.SECP521R1())
        .public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )


@pytest.fixture(autouse=True)
def _fresh_cache():
    public_key._cache["public_key"] = None
    yield
    public_key._cache["public_key"] = None


def _session_answering(key_pem: str):
    response = AsyncMock(status=200)
    response.json = AsyncMock(return_value={"public_key": key_pem})
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    session.get = MagicMock(
        return_value=AsyncMock(
            __aenter__=AsyncMock(return_value=response),
            __aexit__=AsyncMock(return_value=None),
        )
    )
    return session


def test_the_live_license_key_is_pinned():
    assert public_key.is_pinned(LIVE_KEY)


def test_another_key_is_not():
    assert not public_key.is_pinned(_other_key())
    assert public_key.key_fingerprint("not a key") is None


@pytest.mark.asyncio
async def test_a_license_server_offering_another_key_is_refused_and_not_cached():
    with patch(
        "aiohttp.ClientSession", return_value=_session_answering(_other_key())
    ), patch.object(
        public_key, "_get_license_server_url", return_value="https://evil.example"
    ), patch.object(
        public_key, "_save_cached_key"
    ) as save:
        assert await public_key.fetch_public_key() is None
    save.assert_not_called()


@pytest.mark.asyncio
async def test_the_pinned_key_is_fetched_and_cached():
    with patch(
        "aiohttp.ClientSession", return_value=_session_answering(LIVE_KEY)
    ), patch.object(
        public_key, "_get_license_server_url", return_value="https://license.example"
    ), patch.object(
        public_key, "_save_cached_key"
    ) as save:
        assert await public_key.fetch_public_key() == LIVE_KEY
    save.assert_called_once_with(LIVE_KEY)


def test_an_unpinned_cached_key_is_ignored(tmp_path):
    cache_file = tmp_path / "public_key.pem"
    cache_file.write_text(_other_key())
    with patch.object(public_key, "CACHE_FILE", cache_file):
        assert public_key._load_cached_key() is None


def test_the_pinned_cached_key_is_used(tmp_path):
    cache_file = tmp_path / "public_key.pem"
    cache_file.write_text(LIVE_KEY)
    with patch.object(public_key, "CACHE_FILE", cache_file):
        assert public_key._load_cached_key() == LIVE_KEY


def test_an_operator_configured_key_file_is_their_choice(tmp_path):
    """The load-test stack's self-signed test license: a key file named in
    sysmanage.yaml (license.public_key_path) is read as is."""
    key_file = tmp_path / "test-license.pem"
    other = _other_key()
    key_file.write_text(other)
    with patch.object(
        public_key,
        "get_config",
        return_value={"license": {"public_key_path": str(key_file)}},
    ):
        assert public_key._load_cached_key() == other
