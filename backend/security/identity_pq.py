# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's ML-DSA-87 identity key (ROADMAP 28.18).

The identity statement an agent checks before trusting a new TLS certificate
is signed by the server certificate's RSA or ECDSA key, under the CA the agent
pinned.  That whole chain is classical: an attacker able to forge it could move
every agent to a certificate of their choosing.  So the statement also carries
an ML-DSA-87 signature from this key, whose public half the agent PINS the
first time it sees it.  From then on a re-pin needs a valid ML-DSA signature
from the pinned key, which a forged classical chain cannot supply.

The key lives beside the server's TLS identity key (``server.key``) in the
certificates directory, so whatever backs that up covers it too.  Losing it
means every agent that pinned it refuses the next certificate change until it
is re-pinned deliberately -- the same recovery as a replaced CA.
"""

import base64
import functools
import os
from typing import Optional

from cryptography.hazmat.primitives import serialization

from backend.security.certificate_manager import certificate_manager
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.security.identity_pq")

KEY_FILE = "server-identity-mldsa.key"
ALGORITHM = "ML-DSA-87"


@functools.lru_cache(maxsize=1)
def _mldsa():
    """The ML-DSA module, or None when this server's library has none."""
    try:
        # pylint: disable-next=import-outside-toplevel
        from cryptography.hazmat.primitives.asymmetric import mldsa

        mldsa.MLDSA87PrivateKey.generate()
        return mldsa
    except Exception:  # noqa: BLE001  ImportError or UnsupportedAlgorithm
        return None


def key_path():
    return certificate_manager.cert_dir / KEY_FILE


def load_or_create_key():
    """This server's ML-DSA-87 key, created on first use; None if unsupported."""
    mldsa = _mldsa()
    if mldsa is None:
        return None
    path = key_path()
    if path.exists():
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(key, mldsa.MLDSA87PrivateKey):
            logger.error("%s is not an ML-DSA-87 key; not signing with it", path)
            return None
        return key
    key = mldsa.MLDSA87PrivateKey.generate()
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    try:
        # O_EXCL: two workers starting together must not each write a key.
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return load_or_create_key()
    with os.fdopen(fd, "wb") as handle:
        handle.write(pem)
    logger.info("Created this server's ML-DSA-87 identity key at %s", path)
    return key


def sign_statement(statement: bytes) -> Optional[dict]:
    """The statement's post-quantum fields, or None when the library has no ML-DSA."""
    try:
        key = load_or_create_key()
    except (OSError, ValueError) as error:
        logger.error("Could not use the ML-DSA identity key: %s", error)
        return None
    if key is None:
        return None
    return {
        "pq_algorithm": ALGORITHM,
        "pq_public_key": base64.b64encode(key.public_key().public_bytes_raw()).decode(),
        "pq_signature": base64.b64encode(key.sign(statement)).decode(),
    }
