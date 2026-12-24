# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""Checking a sealed escrow copy without opening it (ROADMAP 28.5).

A tenant may leave the operator a copy of its own backup key, sealed on the
tenant's machine to the operator's escrow PUBLIC key (``gpg --encrypt``).
The server never holds a key that opens it.  What it can check, with an
empty GnuPG home of its own, is the outside: the copy is an encrypted
OpenPGP message, sealed to one of the operator key's encryption keys, and
not a secret key or plain data in an armor that only looks sealed.  Whether
the tenant really sealed its secret key inside is the tenant's word; the
page says so.
"""

import logging
import os
import re
import shutil
import subprocess  # nosec B404 - runs gpg with a fixed argv, no shell
import tempfile
from typing import Callable, Optional, Set

from backend.i18n import _

logger = logging.getLogger(__name__)

MAX_SEALED_BYTES = 256 * 1024
_GPG_SECONDS = 60
_MESSAGE_HEADER = "-----BEGIN PGP MESSAGE-----"
_KEY_ID = re.compile(r"^[0-9A-F]{16}\Z")
_PKESK = re.compile(r"^:pubkey enc packet: .*keyid ([0-9A-Fa-f]{16})", re.MULTILINE)
_ENCRYPTED = (":encrypted data packet:", ":aead encrypted packet:")
_PLAIN = (":literal data packet:", ":secret key packet:", ":secret sub key packet:")
# Only ever a parent for mkdtemp's private 0700 directory, never a file.
_DEV_SHM = "/dev/shm"  # nosec B108  # NOSONAR S5443
# gpg-agent's socket path must fit in sun_path (108 bytes).
_SOCKET_PATH_MAX = 107
_HOME_TAIL = len("/sysmanage-sealed-XXXXXXXX/S.gpg-agent.browser")

Runner = Callable[..., subprocess.CompletedProcess]


class SealedCopyRefused(ValueError):
    """The copy is not one the server can accept (said why)."""


def _home_root() -> Optional[str]:
    root = _DEV_SHM if os.path.isdir(_DEV_SHM) else None
    base = root or tempfile.gettempdir()
    if len(os.path.abspath(base)) + _HOME_TAIL <= _SOCKET_PATH_MAX:
        return root
    return "/tmp"  # nosec B108  # NOSONAR S5443 - mkdtemp makes a 0700 dir


def _gpg(args, stdin: bytes, run: Runner) -> subprocess.CompletedProcess:
    gpg = shutil.which("gpg")
    if not gpg:
        raise SealedCopyRefused(
            _("gpg is not installed on the SysManage server; install GnuPG")
        )
    home = tempfile.mkdtemp(prefix="sysmanage-sealed-", dir=_home_root())
    try:
        return run(
            [gpg, "--homedir", home, "--batch", "--no-tty"] + list(args),
            input=stdin,
            capture_output=True,
            timeout=_GPG_SECONDS,
            check=False,
        )
    finally:
        try:
            run(
                [shutil.which("gpgconf") or "gpgconf", "--homedir", home]
                + ["--kill", "all"],
                capture_output=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass  # no agent running: removing the home is what matters
        shutil.rmtree(home, ignore_errors=True)


def encryption_key_ids(public: str, run: Runner = subprocess.run) -> Set[str]:
    """The 16-hex ids of every key in ``public`` that can encrypt."""
    done = _gpg(
        ["--with-colons", "--import-options", "show-only", "--import"],
        public.encode("utf-8"),
        run,
    )
    found = set()
    for line in (done.stdout or b"").decode("utf-8", "replace").splitlines():
        fields = line.split(":")
        if fields[0] in ("pub", "sub") and len(fields) > 11 and "e" in fields[11]:
            if fields[1] not in ("e", "r", "d", "i", "n") and _KEY_ID.match(fields[4]):
                found.add(fields[4])
    return found


def recipients(sealed: str, run: Runner = subprocess.run) -> Set[str]:
    """The key ids an armored encrypted message is sealed to; refused when
    it is not an encrypted message (a secret key, plain data, nothing)."""
    text = sealed.strip() if isinstance(sealed, str) else ""
    if "PRIVATE KEY" in text or text.startswith("restate-secret-key"):
        raise SealedCopyRefused(
            _(
                "That is your secret key itself, not a sealed copy: encrypt it to "
                "the operator's escrow key first"
            )
        )
    if not text.startswith(_MESSAGE_HEADER) or len(text) > MAX_SEALED_BYTES:
        raise SealedCopyRefused(
            _("Paste one armored OpenPGP message (gpg --armor --encrypt)")
        )
    # --list-only: never try to decrypt (a passphrase-sealed message would
    # otherwise wait for a passphrase); the empty home has no key anyway.
    listing_args = ["--pinentry-mode", "loopback", "--passphrase", ""]
    listing_args += ["--list-only", "--list-packets"]
    done = _gpg(listing_args, (text + "\n").encode("utf-8"), run)
    listing = (done.stdout or b"").decode("utf-8", "replace")
    if any(mark in listing for mark in _PLAIN) or not any(
        mark in listing for mark in _ENCRYPTED
    ):
        raise SealedCopyRefused(_("That message is not encrypted to a public key"))
    found = {keyid.upper() for keyid in _PKESK.findall(listing)}
    if not found:
        raise SealedCopyRefused(_("That message is not encrypted to a public key"))
    return found
