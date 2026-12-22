# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Certificate management for mutual TLS authentication.

This module provides utilities for generating, storing, and managing
certificates for both server and client (agent) authentication.
"""

import contextlib
import hashlib
import ipaddress
import os
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional, Tuple

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from backend.config.config import get_config

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
try:
    import msvcrt
except ImportError:  # everything but Windows
    msvcrt = None

# Constants for certificate attributes
LOCATION_SAN_FRANCISCO = "San Francisco"
# X.509 (RFC 5280 ub-common-name): the most a common name may hold.
MAX_COMMON_NAME = 64


def _secure_chmod(path, mode) -> None:
    """``os.chmod`` with the intended cert/key mode (single suppression site).

    Callers pass 0o600 for private keys and 0o644 for the public CA/server
    certs that agents must read to validate the TLS chain.
    """
    # codeql[py/overly-permissive-file] 0600 for private keys; 0644 only for the public CA and server certificates agents must read
    os.chmod(path, mode)  # NOSONAR S2612


def _write_atomically(path: Path, data: bytes, mode: int) -> None:
    """Replace ``path`` with ``data`` in one step, as ``mode``.

    Written to a private (0o600) file beside it and renamed over it, so no
    reader sees a half-written key or certificate, and a private key is never
    readable by others, even for a moment."""
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        _secure_chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


@contextlib.contextmanager
def _exclusive(lock_path: Path):
    """Hold an exclusive lock on ``lock_path`` across processes.

    Several server workers start at once and each makes sure the CA and the
    server certificate exist: unlocked, two of them could each make a CA and
    leave one's certificate beside the other's key, so nothing the server
    issued would verify (seen as "host_certificate_invalid" for a freshly
    issued agent certificate, with pytest-xdist workers sharing a directory
    under emulation, 2026-12-19)."""
    with open(lock_path, "a+b") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        elif msvcrt is not None:
            _lock_windows(handle)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            elif msvcrt is not None:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _lock_windows(handle) -> None:
    """msvcrt's blocking lock gives up after 10 seconds; keep asking."""
    for _attempt in range(30):
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            return
        except OSError:
            time.sleep(1)
    handle.seek(0)
    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)


class CertificateManager:
    """Manages X.509 certificates for mTLS authentication."""

    def __init__(self):
        self.config = get_config()
        # Check environment variable first (for snap/containers)
        cert_path = os.environ.get("SYSMANAGE_CERT_PATH")

        if not cert_path:
            # Set platform-specific default certificate path
            if os.name == "nt":  # Windows
                default_cert_path = r"C:\ProgramData\SysManage\certs"
            else:  # Unix-like (Linux, macOS, BSD)
                default_cert_path = "/etc/sysmanage/certs"

            cert_path = self.config.get("certificates", {}).get(
                "path", default_cert_path
            )

        # A directory of its own under pytest.  PYTEST_VERSION too: it is set
        # for the whole run, and PYTEST_CURRENT_TEST only while a test runs,
        # so a manager made during collection (pytest probing the module-level
        # proxy below) used the real path -- one directory shared by every
        # xdist worker, and /etc/sysmanage/certs itself when run as root.
        if "PYTEST_CURRENT_TEST" in os.environ or "PYTEST_VERSION" in os.environ:
            cert_path = tempfile.mkdtemp(prefix="sysmanage_test_certs_")

        self.cert_dir = Path(cert_path)

        # Try to create the system directory, fall back to local directory if permission/filesystem errors
        try:
            self.cert_dir.mkdir(parents=True, exist_ok=True)
        except OSError as e:  # Catches PermissionError (subclass of OSError)
            # Fall back to local directory in the project
            project_dir = Path(__file__).parent.parent.parent  # Go up to sysmanage root
            fallback_dir = project_dir / ".sysmanage-certs"

            print(
                f"⚠️  Cannot access {cert_path} ({e}), falling back to {fallback_dir}"
            )
            self.cert_dir = fallback_dir
            self.cert_dir.mkdir(parents=True, exist_ok=True)

        # Certificate paths
        self.server_cert_path = self.cert_dir / "server.crt"
        self.server_key_path = self.cert_dir / "server.key"
        self.ca_cert_path = self.cert_dir / "ca.crt"
        self.ca_key_path = self.cert_dir / "ca.key"
        self.lock_path = self.cert_dir / ".certificates.lock"

    def generate_private_key(self) -> rsa.RSAPrivateKey:
        """Generate RSA private key."""
        return rsa.generate_private_key(public_exponent=65537, key_size=3072)

    def _ca_present(self) -> bool:
        return self.ca_cert_path.exists() and self.ca_key_path.exists()

    def ensure_ca_certificate(self) -> None:
        """Ensure CA certificate exists, create if not."""
        if self._ca_present():
            return
        with _exclusive(self.lock_path):
            # Another process may have made it while this one waited.
            if not self._ca_present():
                self._create_ca_certificate()

    def _create_ca_certificate(self) -> None:
        # Generate CA private key
        ca_key = self.generate_private_key()

        # Create CA certificate
        subject = issuer = x509.Name(
            [
                x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
                x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, "CA"),
                x509.NameAttribute(NameOID.LOCALITY_NAME, LOCATION_SAN_FRANCISCO),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "SysManage"),
                x509.NameAttribute(NameOID.COMMON_NAME, "SysManage CA"),
            ]
        )

        ca_cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(timezone.utc))
            .not_valid_after(datetime.now(timezone.utc) + timedelta(days=3650))
            .add_extension(
                x509.SubjectAlternativeName(
                    [
                        x509.DNSName("localhost"),
                    ]
                ),
                critical=False,
            )
            .add_extension(
                x509.BasicConstraints(ca=True, path_length=0),
                critical=True,
            )
            .add_extension(
                x509.KeyUsage(
                    key_cert_sign=True,
                    crl_sign=True,
                    digital_signature=False,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )

        # Save the key, then the certificate: the certificate's arrival is
        # what tells other processes the pair is there (_ca_present).  The
        # CA *certificate* is a public artifact -- agents need to read it to
        # validate the server's TLS chain -- so 0o644 (owner-rw,
        # world-readable) is the correct mode.  CodeQL
        # ``py/overly-permissive-file`` flags the world-readable bit but does
        # not distinguish public certs from private keys; the key is 0o600.
        _write_atomically(
            self.ca_key_path,
            ca_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            ),
            0o600,
        )
        _write_atomically(
            self.ca_cert_path, ca_cert.public_bytes(serialization.Encoding.PEM), 0o644
        )

    # Renew the server's identity certificate this long before it expires:
    # agents verify the server's signed TLS statement against it (25.10).
    SERVER_CERT_RENEW_DAYS = 30

    def _server_certificate_current(self) -> bool:
        if not (self.server_cert_path.exists() and self.server_key_path.exists()):
            return False
        try:
            with open(self.server_cert_path, "rb") as cert_file:
                cert = x509.load_pem_x509_certificate(cert_file.read())
        except (OSError, ValueError):
            return False
        left = cert.not_valid_after_utc - datetime.now(timezone.utc)
        return left > timedelta(days=self.SERVER_CERT_RENEW_DAYS)

    def ensure_server_certificate(self) -> None:
        """Ensure a server certificate exists and is not near expiry.

        It was created once and never renewed, so a year after install it
        expired; agents now check the server's signed statements against it,
        so it is renewed (new key, same CA) 30 days before it runs out.
        """
        if self._server_certificate_current():
            return
        # Outside the lock: it takes the same one.
        self.ensure_ca_certificate()
        with _exclusive(self.lock_path):
            # Another worker may have renewed it while this one waited.
            if not self._server_certificate_current():
                self._create_server_certificate()

    def _create_server_certificate(self) -> None:
        # Load CA certificate and key
        with open(self.ca_cert_path, "rb") as cert_file:
            ca_cert = x509.load_pem_x509_certificate(cert_file.read())

        with open(self.ca_key_path, "rb") as key_file:
            ca_key = serialization.load_pem_private_key(key_file.read(), password=None)

        # Generate server private key
        server_key = self.generate_private_key()

        # Create server certificate
        subject = x509.Name(
            [
                x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
                x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, "CA"),
                x509.NameAttribute(NameOID.LOCALITY_NAME, LOCATION_SAN_FRANCISCO),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "SysManage"),
                x509.NameAttribute(NameOID.COMMON_NAME, "SysManage Server"),
            ]
        )

        # Get server hostname from config
        server_hostname = self.config.get("api", {}).get("host", "localhost")

        server_cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_cert.subject)
            .public_key(server_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now(timezone.utc))
            .not_valid_after(datetime.now(timezone.utc) + timedelta(days=365))
            .add_extension(
                x509.SubjectAlternativeName(
                    [
                        x509.DNSName("localhost"),
                        x509.DNSName(server_hostname),
                        x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                        x509.IPAddress(ipaddress.IPv6Address("::1")),
                    ]
                ),
                critical=False,
            )
            .add_extension(
                x509.BasicConstraints(ca=False, path_length=None),
                critical=True,
            )
            .add_extension(
                x509.KeyUsage(
                    key_cert_sign=False,
                    crl_sign=False,
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=True,
                    data_encipherment=False,
                    key_agreement=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.ExtendedKeyUsage(
                    [
                        x509.oid.ExtendedKeyUsageOID.SERVER_AUTH,
                    ]
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()),
                critical=False,
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )

        # Save the key, then the certificate.  The server cert is a public
        # artifact and must be world-readable so client tooling that runs as
        # non-root can validate the chain; the key stays 0o600.  See the CA
        # block for the CodeQL FP rationale.
        _write_atomically(
            self.server_key_path,
            server_key.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            ),
            0o600,
        )
        _write_atomically(
            self.server_cert_path,
            server_cert.public_bytes(serialization.Encoding.PEM),
            0o644,
        )

    # Agent certificates last a year; agents renew 30 days before expiry
    # (ROADMAP 25.10).
    CLIENT_CERT_DAYS = 365

    def _load_ca(self):
        """The CA certificate and its private key."""
        self.ensure_ca_certificate()
        with open(self.ca_cert_path, "rb") as cert_file:
            ca_cert = x509.load_pem_x509_certificate(cert_file.read())
        with open(self.ca_key_path, "rb") as key_file:
            ca_key = serialization.load_pem_private_key(key_file.read(), password=None)
        return ca_cert, ca_key

    def issue_client_certificate(
        self, public_key, hostname: str, host_id: str
    ) -> x509.Certificate:
        """Sign a client certificate for ``public_key``, naming the host.

        The subject is set here -- CN = the host's name, OU = its id -- never
        taken from the requester, so a host cannot ask for another's identity.
        The host is known by its id; the CN is for people, and is cut to the
        64 characters X.509 allows (the SAN keeps the whole name), so a long
        host name cannot fail the issue.
        """
        ca_cert, ca_key = self._load_ca()
        common_name = (hostname or str(host_id))[:MAX_COMMON_NAME]
        subject = x509.Name(
            [
                x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
                x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, "CA"),
                x509.NameAttribute(NameOID.LOCALITY_NAME, LOCATION_SAN_FRANCISCO),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "SysManage Agent"),
                x509.NameAttribute(NameOID.COMMON_NAME, common_name),
                x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, str(host_id)),
            ]
        )
        now = datetime.now(timezone.utc)
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_cert.subject)
            .public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now)
            .not_valid_after(now + timedelta(days=self.CLIENT_CERT_DAYS))
            .add_extension(
                x509.SubjectAlternativeName([x509.DNSName(hostname)]),
                critical=False,
            )
            .add_extension(
                x509.BasicConstraints(ca=False, path_length=None),
                critical=True,
            )
            .add_extension(
                x509.KeyUsage(
                    key_cert_sign=False,
                    crl_sign=False,
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=True,
                    data_encipherment=False,
                    key_agreement=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH]),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(public_key),
                critical=False,
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )

    def issue_proxy_certificate(self, public_key, name: str) -> x509.Certificate:
        """Sign a TLS server certificate for a storage host's restate-proxy
        (ROADMAP 25.5), naming ``name`` -- the address hosts reach it at, a
        host name or an IP address.  Only the public key comes from the
        storage host; the name is the target's, never the requester's."""
        ca_cert, ca_key = self._load_ca()
        try:
            alt: x509.GeneralName = x509.IPAddress(ipaddress.ip_address(name))
        except ValueError:
            alt = x509.DNSName(name)
        subject = x509.Name(
            [
                x509.NameAttribute(
                    NameOID.ORGANIZATION_NAME, "SysManage restate-proxy"
                ),
                x509.NameAttribute(NameOID.COMMON_NAME, name[:MAX_COMMON_NAME]),
            ]
        )
        now = datetime.now(timezone.utc)
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_cert.subject)
            .public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=self.CLIENT_CERT_DAYS))
            .add_extension(x509.SubjectAlternativeName([alt]), critical=False)
            .add_extension(
                x509.BasicConstraints(ca=False, path_length=None), critical=True
            )
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=True,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(public_key),
                critical=False,
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, hashes.SHA256())
        )

    def generate_client_certificate(
        self, hostname: str, host_id: str
    ) -> Tuple[bytes, bytes]:
        """Generate a key and client certificate for a host (key made here).

        Kept for the approval paths that record a certificate on the host
        row.  Agents get theirs from a certificate request instead, so their
        private key never leaves the host (``issue_client_certificate``).
        """
        client_key = self.generate_private_key()
        client_cert = self.issue_client_certificate(
            client_key.public_key(), hostname, host_id
        )
        cert_pem = client_cert.public_bytes(serialization.Encoding.PEM)
        key_pem = client_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        return cert_pem, key_pem

    def get_server_certificate_fingerprint(self) -> str:  # pylint: disable=invalid-name
        """Get server certificate SHA256 fingerprint for client pinning."""
        self.ensure_server_certificate()

        with open(self.server_cert_path, "rb") as cert_file:
            cert = x509.load_pem_x509_certificate(cert_file.read())

        fingerprint = hashlib.sha256(
            cert.public_bytes(serialization.Encoding.DER)
        ).hexdigest()
        return fingerprint.upper()

    def get_ca_certificate(self) -> bytes:
        """Get CA certificate in PEM format."""
        self.ensure_ca_certificate()

        with open(self.ca_cert_path, "rb") as cert_file:
            return cert_file.read()

    def validate_client_certificate(self, cert_pem: bytes) -> Optional[Tuple[str, int]]:
        """Validate client certificate and return hostname and host_id if valid."""
        try:
            cert = x509.load_pem_x509_certificate(cert_pem)

            # Ensure CA certificate exists
            self.ensure_ca_certificate()

            # Load CA certificate for validation
            with open(self.ca_cert_path, "rb") as cert_file:
                ca_cert = x509.load_pem_x509_certificate(cert_file.read())

            # Signed by our CA -- the signature, not just a matching issuer
            # name, which anyone can write into a certificate.
            try:
                cert.verify_directly_issued_by(ca_cert)
            except (ValueError, TypeError, InvalidSignature):
                return None

            # Check if certificate is still valid
            now = datetime.now(timezone.utc)
            if now < cert.not_valid_before_utc or now > cert.not_valid_after_utc:
                return None

            # Extract hostname and host_id from certificate
            hostname = None
            host_id = None

            for attribute in cert.subject:
                if attribute.oid == NameOID.COMMON_NAME:
                    hostname = attribute.value
                elif attribute.oid == NameOID.ORGANIZATIONAL_UNIT_NAME:
                    host_id = attribute.value  # Keep as UUID string

            if hostname and host_id:
                return hostname, host_id

            return None

        except Exception:
            return None


# Global certificate manager instance - lazy initialization
_CERTIFICATE_MANAGER = None  # pylint: disable=invalid-name


def get_certificate_manager():
    """Get the global certificate manager instance."""
    global _CERTIFICATE_MANAGER  # pylint: disable=global-statement
    if _CERTIFICATE_MANAGER is None:
        _CERTIFICATE_MANAGER = CertificateManager()
    return _CERTIFICATE_MANAGER


class _CertificateManagerProxy:
    """Proxy to lazily initialize certificate manager."""

    def __getattr__(self, name):
        return getattr(get_certificate_manager(), name)


# For backwards compatibility
certificate_manager = _CertificateManagerProxy()
