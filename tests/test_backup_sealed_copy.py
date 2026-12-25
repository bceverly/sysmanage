# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The tenant's sealed escrow copy, checked from the outside with real gpg
(ROADMAP 28.5): an encrypted message sealed to the operator's escrow key is
taken; a secret key, plain data or a copy sealed to another key is not.  The
server never holds a key that could open it."""

# pylint: disable=redefined-outer-name

import os
import shutil
import subprocess  # nosec B404 - the test drives gpg with fixed argv
import tempfile

import pytest

from backend.services import backup_sealed_copy as sealed_copy

pytestmark = pytest.mark.skipif(shutil.which("gpg") is None, reason="needs gpg")


def _gpg(home, *args, stdin=None):
    done = subprocess.run(  # nosec B603
        ["gpg", "--homedir", home, "--batch", "--no-tty", "--pinentry-mode",
         "loopback", "--passphrase", "", *args],
        input=stdin, capture_output=True, timeout=120, check=True,
    )  # fmt: skip
    return done.stdout.decode()


def _keypair(home, uid):
    _gpg(home, "--quick-gen-key", uid, "rsa2048", "sign,cert", "never")
    listing = _gpg(home, "--with-colons", "--list-keys", uid)
    fpr = next(
        line.split(":")[9] for line in listing.splitlines() if line.startswith("fpr:")
    )
    _gpg(home, "--quick-add-key", fpr, "rsa2048", "encr", "never")
    return fpr


@pytest.fixture(scope="module")
def keys():
    # mkdtemp, not tmp_path: gpg-agent's socket path must stay short.
    home = tempfile.mkdtemp(prefix="sm-sealed-")
    # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions -- 0700 is owner-only, what gpg requires of its home
    os.chmod(home, 0o700)
    try:
        operator = _keypair(home, "Operator Escrow <op@example.lab>")
        other = _keypair(home, "Somebody Else <else@example.lab>")
        yield {
            "home": home,
            "operator": operator,
            "operator_pub": _gpg(home, "--armor", "--export", operator),
            "other": other,
        }
    finally:
        subprocess.run(["gpgconf", "--homedir", home, "--kill", "all"],  # nosec B603 B607
                       capture_output=True, check=False)  # fmt: skip
        shutil.rmtree(home, ignore_errors=True)


def _seal(keys, recipient, data=b"restate-secret-key 1\nseed x\n"):
    return _gpg(keys["home"], "--trust-model", "always", "--armor", "--encrypt",
                "-r", recipient, stdin=data)  # fmt: skip


def test_the_operator_key_names_its_encryption_key(keys):
    found = sealed_copy.encryption_key_ids(keys["operator_pub"])
    assert len(found) == 1 and keys["operator"][-16:] not in found  # the subkey


def test_a_copy_sealed_to_the_operator_key_is_recognized(keys):
    operator_ids = sealed_copy.encryption_key_ids(keys["operator_pub"])
    assert sealed_copy.recipients(_seal(keys, keys["operator"])) == operator_ids
    other = sealed_copy.recipients(_seal(keys, keys["other"]))
    assert other and not other & operator_ids


def test_a_secret_key_or_plain_data_is_refused(keys):
    secret = _gpg(keys["home"], "--armor", "--export-secret-keys", keys["operator"])
    plain = _gpg(keys["home"], "--armor", "--store", stdin=b"not sealed")
    for text in (secret, plain, "restate-secret-key 1\nseed x\n", "hello"):
        with pytest.raises(sealed_copy.SealedCopyRefused):
            sealed_copy.recipients(text)


def test_a_passphrase_only_message_is_refused(keys):
    symmetric = subprocess.run(  # nosec B603 B607
        ["gpg", "--homedir", keys["home"], "--batch", "--pinentry-mode", "loopback",
         "--passphrase", "pw", "--armor", "--symmetric"],
        input=b"secret", capture_output=True, timeout=60, check=True,
    ).stdout.decode()  # fmt: skip
    with pytest.raises(sealed_copy.SealedCopyRefused):
        sealed_copy.recipients(symmetric)
