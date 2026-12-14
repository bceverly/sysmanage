# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""The server's own TLS certificate, and whether a stronger one exists (28.29).

A server-wide tick (one worker: ``singleton_task``) reads the chain nginx
presents (backend/security/server_certificate.py) every few hours and keeps
the result in the server settings, so every worker answers from the same
copy.  ``view()`` adds what the banner needs:

* ``weak``           the chain is below current classical guidance (an RSA
                     key under 2048 bits, SHA-1 ...): replace it.
* ``agents_first``   a vendor issues post-quantum certificates, but some
                     connected agents could not validate one: upgrade them
                     first, never switch and strand them.
* ``issuer_offers``  the server's own issuer offers post-quantum certificates.
* ``pq_available``   another vendor does.

An expiring certificate is not this banner's business.  The banner is hidden
only by ``security.server_certificate_banner: false`` in sysmanage.yaml.
"""

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import Dict, List, Optional

from cryptography import x509

from backend.config import settings_service
from backend.security import pq_cert_vendors
from backend.security import server_certificate as cert_reader
from backend.startup.leadership import singleton_task
from backend.startup.tick_runner import run_periodic

logger = logging.getLogger(__name__)

REPORT_SETTING = "server_certificate_report"
TICK_INTERVAL_SECONDS = 6 * 3600
ERROR_BACKOFF_SECONDS = 600
LISTED = 50

_TASK: Optional[asyncio.Task] = None
_OPENSSL = re.compile(r"OpenSSL (\d+)\.(\d+)")


# --- reading and keeping it -------------------------------------------------


def _target():
    # pylint: disable-next=import-outside-toplevel
    from backend.security import agent_mtls

    return agent_mtls._probe_target()  # pylint: disable=protected-access


def _app_config() -> Dict:
    # pylint: disable-next=import-outside-toplevel
    from backend.config import config

    return config.get_config() or {}


def read_chain():
    """(chain, source, error): ``source`` is ``handshake``, ``handshake+file``
    or ``file``; ``error`` a code when nothing could be read."""
    files = cert_reader.configured_files(_app_config())
    target = _target()
    handshake_error = "no_https_name"
    if target is not None:
        try:
            ders = cert_reader.handshake(*target)
            chain = [x509.load_der_x509_certificate(der) for der in ders]
            if len(chain) == 1:
                chain, completed = cert_reader.complete_from_files(chain[0], files)
                return chain, "handshake+file" if completed else "handshake", None
            if chain:
                return chain, "handshake", None
            handshake_error = "no_certificate"
        except (OSError, ValueError) as error:
            logger.info("Server certificate: handshake to %s failed: %s", target, error)
            handshake_error = "handshake_failed"
    for path in files:
        try:
            chain = cert_reader.load_file(path)
        except (OSError, ValueError) as error:
            logger.info("Server certificate: %s not read: %s", path, error)
            continue
        if chain:
            return chain, "file", None
    return [], None, handshake_error


def refresh(now: Optional[datetime] = None) -> Dict:
    """Read the chain now and keep the result.  Never raises."""
    now = now or datetime.now(timezone.utc)
    try:
        chain, source, error = read_chain()
        report = cert_reader.analyze(chain, source, now) if chain else {}
    except Exception:  # pylint: disable=broad-exception-caught
        logger.exception("Server certificate: could not be described")
        report, error = {}, "unreadable"
    report["checked_at"] = now.isoformat()
    report["error"] = None if report.get("leaf") else error
    settings_service.set_setting(REPORT_SETTING, report)
    return report


def cached() -> Optional[Dict]:
    """The last report any worker kept, or None before the first."""
    value = settings_service.get_setting(REPORT_SETTING)
    return value if isinstance(value, dict) else None


async def server_certificate_tick_service() -> None:
    await run_periodic(
        "Server certificate check",
        refresh,
        TICK_INTERVAL_SECONDS,
        ERROR_BACKOFF_SECONDS,
        logger=logger,
    )


def start_if_licensed():
    """Every edition: start the tick on one worker.  Never fatal."""
    global _TASK  # pylint: disable=global-statement
    if _TASK is not None and not _TASK.done():
        return _TASK
    coro = server_certificate_tick_service()
    try:
        _TASK = singleton_task(coro)
        return _TASK
    except Exception as exc:  # pylint: disable=broad-except
        coro.close()  # never started: no "never awaited" warning
        logger.warning("Server certificate tick did not start: %s", exc)
        return None


# --- which agents could validate an ML-DSA certificate ----------------------


def agent_capability(host) -> str:
    """``can``, ``cannot`` or ``unknown``, with nothing taken on the agent's
    word alone.  The post-quantum channel (28.23) proves the agent verifies
    ML-DSA signatures -- the server ran that handshake.  A TLS handshake with
    an ML-DSA certificate also needs the agent's TLS library to take ML-DSA
    signatures: OpenSSL 3.5 or later.  LibreSSL is not known to, so it counts
    as cannot until shown otherwise."""
    channel = getattr(host, "pq_channel", None)
    if channel == "none":
        return "cannot"
    if channel != "authenticated":
        return "unknown"
    library = getattr(host, "tls_library", None) or ""
    found = _OPENSSL.search(library)
    if found:
        return (
            "can" if (int(found.group(1)), int(found.group(2))) >= (3, 5) else "cannot"
        )
    return "cannot" if "LibreSSL" in library else "unknown"


class AgentTally:
    """Counts hosts by ``agent_capability`` and lists the ones that are not
    ``can``.  Fed by post_quantum.fleet's single pass over the hosts."""

    def __init__(self):
        self.counts = {"can": 0, "cannot": 0, "unknown": 0}
        self.blocking: List[Dict] = []

    def add(self, host, tenant_id) -> None:
        """Count one approved, recently seen host."""
        verdict = agent_capability(host)
        self.counts[verdict] += 1
        if verdict != "can":
            self.blocking.append(
                {
                    "id": str(host.id),
                    "fqdn": host.fqdn,
                    "tenant_id": str(tenant_id) if tenant_id else None,
                    "capability": verdict,
                    "pq_channel": getattr(host, "pq_channel", None),
                    "tls_library": getattr(host, "tls_library", None),
                }
            )

    def result(self) -> Dict:
        """The counts and the first ``LISTED`` hosts holding the switch back."""
        self.blocking.sort(key=lambda row: (row["capability"], row["fqdn"] or ""))
        return {**self.counts, "blocking": self.blocking[:LISTED]}


# --- what the banner says ---------------------------------------------------


def banner_shown() -> bool:
    """``security.server_certificate_banner`` in sysmanage.yaml (see config)."""
    # pylint: disable-next=import-outside-toplevel
    from backend.config import config

    return config.is_server_certificate_banner_shown()


def banner_kind(report, issuer, offered, agents) -> Optional[str]:
    """Which banner the facts call for (see the module docstring), or None."""
    if not report or not report.get("leaf"):
        return None
    if report.get("weaknesses"):
        return "weak"
    if report.get("strength") != cert_reader.CLASSICAL or not offered:
        return None
    if agents.get("cannot", 0) + agents.get("unknown", 0) > 0:
        return "agents_first"
    if issuer and issuer["status"] == pq_cert_vendors.AVAILABLE:
        return "issuer_offers"
    return "pq_available"


def view(agents: Optional[Dict] = None, vendors: Optional[List[Dict]] = None) -> Dict:
    """Everything the card and the banner show."""
    vendors = pq_cert_vendors.shipped() if vendors is None else vendors
    agents = agents or {"can": 0, "cannot": 0, "unknown": 0, "blocking": []}
    report = cached()
    leaf = (report or {}).get("leaf")
    issuer = pq_cert_vendors.issuer_vendor(leaf, vendors)
    # Only a public CA's post-quantum offer raises the banner (Bryan
    # 2026-12-14): private CA products can already issue ML-DSA, but nagging
    # every self-signed install now would mostly say "upgrade agents first".
    # The card still lists every vendor; weak certificates always warn.
    offered = pq_cert_vendors.available(vendors, public_only=True)
    reviewed = [str(v.get("last_reviewed")) for v in vendors]
    return {
        "report": report,
        "issuer_vendor": pq_cert_vendors.public_entry(issuer) if issuer else None,
        "vendors": [pq_cert_vendors.public_entry(v) for v in vendors],
        "available": [pq_cert_vendors.public_entry(v) for v in offered],
        "agents": agents,
        "kind": banner_kind(report, issuer, offered, agents),
        "banner": banner_shown(),
        "vendors_reviewed": max(reviewed) if reviewed else None,
    }
