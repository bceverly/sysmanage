# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Keep every test away from the machine's real license key cache.

``backend.licensing.public_key`` caches the license server's public key in
/var/lib/sysmanage/license, which a developer's own server reads and which a
dev box lets the developer's user write.  On 2026-12-18 a test that patched a
path the code no longer used wrote ``error-key-data`` there, and the dev
server then refused its license ("not a valid PEM key").  This fixture points
the cache at a per-test directory; a test that patches the path itself still
wins inside its own ``patch``.
"""

import pytest


@pytest.fixture(autouse=True)
def _no_real_license_key_cache(monkeypatch, tmp_path):
    from backend.licensing import public_key  # noqa: PLC0415

    cache_dir = tmp_path / "license-key-cache"
    monkeypatch.setattr(public_key, "CACHE_DIR", cache_dir)
    monkeypatch.setattr(public_key, "CACHE_FILE", cache_dir / "public_key.pem")


@pytest.fixture(autouse=True)
def _no_host_dev_module_trust(request, monkeypatch):
    """The machine's own sysmanage.yaml may name a development module signing
    trust file (license.dev_module_trust_file, as gdr-t14's does); a test must
    never trust that host's extra keys.  Tests of the setting itself
    (test_licensing_dev_module_trust.py) read it on purpose."""
    from backend.licensing import dev_trust  # pylint: disable=import-outside-toplevel

    monkeypatch.setattr(dev_trust, "_CACHE", {})
    if request.module.__name__.rsplit(".", 1)[-1] != "test_licensing_dev_module_trust":
        monkeypatch.setattr(dev_trust, "configured_path", lambda: None)
    yield
