# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Graylog health monitoring service for tracking integration status.
Periodically checks Graylog server health and detects available input ports.
"""

import asyncio
import logging
import socket
from datetime import datetime, timezone
from urllib.parse import urlparse

from backend.persistence.db import get_db
from backend.persistence.models import GraylogIntegrationSettings
from backend.startup.tick_runner import run_periodic

logger = logging.getLogger(__name__)


async def check_graylog_health():
    """One check, on a worker thread: synchronous database and HTTP work that
    on the event loop held up every connected agent (Phase 22.3)."""
    await asyncio.to_thread(check_graylog_health_now)


def _tcp_connect_result(graylog_host, port):
    """Return connect_ex()'s result for a TCP probe of graylog_host:port."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(2)
    result = sock.connect_ex((graylog_host, port))
    sock.close()
    return result


def _check_gelf_tcp(graylog_host):
    """Return 12201 if the GELF TCP input is open, else None."""
    try:
        if _tcp_connect_result(graylog_host, 12201) == 0:
            logger.debug("GELF TCP port 12201 is open")
            return 12201
    except Exception as e:
        logger.debug("Error checking GELF TCP port: %s", e)
    return None


def _check_syslog_tcp(graylog_host):
    """Return the first open Syslog TCP port (1514, then 514), else None."""
    for port in [1514, 514]:
        try:
            if _tcp_connect_result(graylog_host, port) == 0:
                logger.debug("Syslog TCP port %s is open", port)
                return port
        except Exception as e:
            logger.debug("Error checking Syslog TCP port %s: %s", port, e)
    return None


def _check_syslog_udp(syslog_tcp_port):
    """Return the Syslog UDP port, assumed open where Syslog TCP was."""
    syslog_udp_port = None
    for port in [1514, 514]:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(2)
            # For UDP, we can't really "connect", so we just check if we can send
            # We'll assume it's available if the previous TCP check succeeded
            if syslog_tcp_port is not None and syslog_tcp_port == port:
                syslog_udp_port = port
                logger.debug("Syslog UDP port %s assumed available", port)
            sock.close()
            if syslog_udp_port is not None:
                break
        except Exception as e:
            logger.debug("Error checking Syslog UDP port %s: %s", port, e)
    return syslog_udp_port


def _check_windows_sidecar(graylog_host):
    """Return 5044 if the Windows Sidecar / Beats input is open, else None."""
    try:
        if _tcp_connect_result(graylog_host, 5044) == 0:
            logger.debug("Windows Sidecar port 5044 is open")
            return 5044
    except Exception as e:
        logger.debug("Error checking Windows Sidecar port: %s", e)
    return None


def _update_graylog_ports(db, settings, graylog_host):
    """Detect the Graylog input ports and store them on ``settings``."""
    # Detect available Graylog input ports
    # GELF TCP: typically 12201
    # Syslog TCP: typically 514 or 1514
    # Syslog UDP: typically 514 or 1514
    # Windows Sidecar (Beats): typically 5044

    # Check GELF TCP (12201)
    gelf_tcp_port = _check_gelf_tcp(graylog_host)
    # Check Syslog TCP (1514, then 514)
    syslog_tcp_port = _check_syslog_tcp(graylog_host)
    # Check Syslog UDP (1514, then 514)
    # For UDP, we assume it's available if the TCP port is open on the same port
    syslog_udp_port = _check_syslog_udp(syslog_tcp_port)
    # Check Windows Sidecar / Beats (5044)
    windows_sidecar_port = _check_windows_sidecar(graylog_host)

    has_gelf_tcp = gelf_tcp_port is not None
    has_syslog_tcp = syslog_tcp_port is not None
    has_syslog_udp = syslog_udp_port is not None
    has_windows_sidecar = windows_sidecar_port is not None

    # Update the database with detected ports
    settings.has_gelf_tcp = has_gelf_tcp
    settings.gelf_tcp_port = gelf_tcp_port
    settings.has_syslog_tcp = has_syslog_tcp
    settings.syslog_tcp_port = syslog_tcp_port
    settings.has_syslog_udp = has_syslog_udp
    settings.syslog_udp_port = syslog_udp_port
    settings.has_windows_sidecar = has_windows_sidecar
    settings.windows_sidecar_port = windows_sidecar_port
    settings.inputs_last_checked = datetime.now(timezone.utc)

    db.commit()
    logger.info(
        "Graylog health check completed - GELF TCP: %s, Syslog TCP: %s, Syslog UDP: %s, Windows Sidecar: %s",
        has_gelf_tcp,
        has_syslog_tcp,
        has_syslog_udp,
        has_windows_sidecar,
    )


def check_graylog_health_now():  # NOSONAR
    """
    Check Graylog server health and detect available input ports.
    Updates the database with the results.
    """
    try:
        db = next(get_db())
    except Exception as e:
        logger.exception("Failed to get database connection: %s", e)
        return

    try:
        # Get Graylog integration settings
        settings = db.query(GraylogIntegrationSettings).first()

        if not settings or not settings.enabled:
            # Graylog integration is not enabled, skip health check
            return

        # Get the Graylog URL
        graylog_url = settings.graylog_url
        if not graylog_url:
            logger.warning("Graylog integration enabled but no URL configured")
            return

        # Extract hostname from graylog_url
        parsed_url = urlparse(graylog_url)
        graylog_host = parsed_url.hostname or graylog_url.split("://")[-1].split(":")[0]

        logger.debug("Checking Graylog health for host: %s", graylog_host)

        _update_graylog_ports(db, settings, graylog_host)

    except Exception as e:
        logger.exception("Error checking Graylog health: %s", e)
        db.rollback()
    finally:
        db.close()


async def graylog_health_monitor_service():
    """
    Background service that runs Graylog health checks every 5 minutes.
    """
    # Every 5 minutes, jittered, first check at a random moment (Phase 22.3).
    await run_periodic(
        "Graylog health monitor", check_graylog_health, 300, 60, logger=logger
    )
