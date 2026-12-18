# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
CORS configuration module for the SysManage server.

This module provides functions to generate and configure CORS origins including
dynamic hostname discovery, network interface detection, and domain variations.
"""

import os
import socket

from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.startup.cors")


def _origin_pair(host, web_ui_port, backend_api_port):
    """The two HTTP CORS origins (web UI + backend API) for ``host``."""
    return [
        f"http://{host}:{web_ui_port}",  # NOSONAR - HTTP CORS origin needed for development/mixed environments
        f"http://{host}:{backend_api_port}",  # NOSONAR
    ]


def _hostname_origins(web_ui_port, backend_api_port):
    """Origins for the system hostname, its FQDN and common domain variations."""
    cors_origins = []
    try:
        hostname = socket.gethostname()
        logger.info("System hostname: %s", hostname)
        if hostname and hostname != "localhost":
            hostname_origins = _origin_pair(hostname, web_ui_port, backend_api_port)
            logger.info("Adding hostname origins: %s", hostname_origins)
            cors_origins.extend(hostname_origins)

        # Add FQDN if different from hostname
        cors_origins.extend(_fqdn_origins(hostname, web_ui_port, backend_api_port))

        # Add common domain variations
        hostname_variations = [
            f"{hostname}.local",
            f"{hostname}.lan",
            f"{hostname}.theeverlys.lan",
            f"{hostname}.theeverlys.com",
        ]
        logger.info("Testing hostname variations: %s", hostname_variations)

        for variation in hostname_variations:
            variation_origins = _origin_pair(variation, web_ui_port, backend_api_port)
            logger.info(
                "Adding variation origins for %s: %s", variation, variation_origins
            )
            cors_origins.extend(variation_origins)
    except Exception as e:
        logger.warning("Failed to process hostname variations: %s", e)
    return cors_origins


def _fqdn_origins(hostname, web_ui_port, backend_api_port):
    """Origins for the FQDN when it differs from the hostname."""
    try:
        fqdn = socket.getfqdn()
        logger.info("System FQDN: %s", fqdn)
        if fqdn and fqdn != hostname and fqdn != "localhost":
            fqdn_origins = _origin_pair(fqdn, web_ui_port, backend_api_port)
            logger.info("Adding FQDN origins: %s", fqdn_origins)
            return fqdn_origins
    except Exception as e:
        logger.warning("Failed to get FQDN: %s", e)
    return []


def _host_ip_origins(web_ui_port, backend_api_port):
    """Origins for the IP the hostname resolves to."""
    try:
        hostname_for_ip = socket.gethostname()
        logger.info("Getting IP for hostname: %s", hostname_for_ip)
        host_ip = socket.gethostbyname(hostname_for_ip)
        logger.info("Resolved host IP: %s", host_ip)
        if host_ip and host_ip != "127.0.0.1":
            ip_origins = _origin_pair(host_ip, web_ui_port, backend_api_port)
            logger.info("Adding IP origins: %s", ip_origins)
            return ip_origins
    except Exception as e:
        logger.warning("Failed to get network interface IPs: %s", e)
    return []


def _interface_origins(netifaces, interface, web_ui_port, backend_api_port):
    """Origins for every usable IPv4 address of one network interface."""
    cors_origins = []
    try:
        addresses = netifaces.ifaddresses(interface)
        if netifaces.AF_INET not in addresses:
            return cors_origins
        for addr_info in addresses[netifaces.AF_INET]:
            ip = addr_info.get("addr")
            if ip and ip != "127.0.0.1" and not ip.startswith("169.254"):
                interface_origins = _origin_pair(ip, web_ui_port, backend_api_port)
                logger.info(
                    "Adding interface %s IP origins: %s",
                    interface,
                    interface_origins,
                )
                cors_origins.extend(interface_origins)
    except Exception as e:
        logger.warning("Failed to get addresses for interface %s: %s", interface, e)
    return cors_origins


def _socket_fallback_origins(web_ui_port, backend_api_port):
    """Fallback method using socket - get local IP by connecting to a remote address."""
    logger.info("netifaces not available, using socket fallback method")
    try:
        # Create a socket and connect to a remote address to get local IP
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            # Connect to a public DNS server (doesn't actually send data)
            s.connect(("8.8.8.8", 80))  # NOSONAR
            local_ip = s.getsockname()[0]
            logger.info("Detected local IP via socket method: %s", local_ip)
            if local_ip and local_ip != "127.0.0.1":
                fallback_origins = _origin_pair(local_ip, web_ui_port, backend_api_port)
                logger.info("Adding fallback IP origins: %s", fallback_origins)
                return fallback_origins
    except Exception as e:
        logger.warning("Failed to get local IP via socket fallback: %s", e)
    return []


def _all_interface_origins(web_ui_port, backend_api_port):
    """Origins for all network interface IPs (netifaces, else a socket probe)."""
    cors_origins = []
    try:
        import netifaces

        logger.info("Getting all network interface IPs using netifaces")
        for interface in netifaces.interfaces():
            cors_origins.extend(
                _interface_origins(netifaces, interface, web_ui_port, backend_api_port)
            )
    except ImportError:
        cors_origins.extend(_socket_fallback_origins(web_ui_port, backend_api_port))
    except Exception as e:
        logger.warning("Failed to get all network interface IPs: %s", e)
    return cors_origins


def get_cors_origins(web_ui_port, backend_api_port):  # NOSONAR
    """Generate CORS origins including dynamic hostname discovery."""
    logger.info("=== CORS ORIGINS GENERATION START ===")
    logger.info("Web UI port: %s, Backend API port: %s", web_ui_port, backend_api_port)

    # Check if running in CI mode - skip slow hostname resolution
    ci_mode = os.getenv("SYSMANAGE_CI_MODE", "").lower() == "true"
    if ci_mode:
        logger.info("CI mode detected - using minimal CORS origins")
        return [
            f"http://localhost:{web_ui_port}",
            f"http://localhost:{backend_api_port}",
            f"http://127.0.0.1:{web_ui_port}",
            f"http://127.0.0.1:{backend_api_port}",
        ]

    cors_origins = []

    # Always add localhost for development
    localhost_origins = [
        f"http://localhost:{web_ui_port}",
        f"http://localhost:{backend_api_port}",
        f"http://127.0.0.1:{web_ui_port}",
        f"http://127.0.0.1:{backend_api_port}",
    ]
    logger.info("Adding localhost origins: %s", localhost_origins)
    cors_origins.extend(localhost_origins)

    # Get system hostname and add variations
    cors_origins.extend(_hostname_origins(web_ui_port, backend_api_port))

    # Get network interface IPs
    cors_origins.extend(_host_ip_origins(web_ui_port, backend_api_port))

    # Get all network interface IPs (skip in CI mode for faster startup)
    ci_mode = os.getenv("SYSMANAGE_CI_MODE", "").lower() in ("true", "1", "yes")
    if ci_mode:
        logger.info(
            "CI mode detected - skipping network interface discovery for faster startup"
        )
    else:
        cors_origins.extend(_all_interface_origins(web_ui_port, backend_api_port))

    logger.info("Total CORS origins before deduplication: %d", len(cors_origins))
    unique_origins = list(set(cors_origins))  # Remove duplicates
    logger.info("Total CORS origins after deduplication: %d", len(unique_origins))
    logger.info("Final CORS origins: %s", unique_origins)
    logger.info("=== CORS ORIGINS GENERATION COMPLETE ===")
    return unique_origins
