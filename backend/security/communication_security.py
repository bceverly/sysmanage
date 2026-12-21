# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Communication security validation for agent-server WebSocket connections.
Implements authentication, message integrity, and secure communication protocols.
"""

import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from backend.config.config import get_config
from backend.i18n import _
from backend.utils.verbosity_logger import sanitize_log

logger = logging.getLogger(__name__)

# Constants for log message formats
LOG_MSG_FROM_CONNECTION = "%s from connection %s"

# Results of work the server sent are exempt from the 30-minute message age
# limit.  An agent that loses the server mid-job keeps its result and sends it
# on reconnect; rejected as "too old", an automatic update run whose host was
# cut off for over 30 minutes sat "queued" for 12 hours and stalled its
# rollout (lab, 2026-11-17).  Each still arrives over the host's own
# authenticated connection, and each handler acts only on that host's own
# pending work, so a late or repeated copy changes nothing it should not:
# update_apply_result closes only that host's pending logs and queued runs;
# command_result closes the queued command it names; backup_result and
# cloud_backup_result answer a pending run of that host by id and ignore a
# finished one; so does offsite_cloud_result (27.3: an upload can run for
# days, and its result waits in the agent until the server is back).
LATE_RESULT_TYPES = frozenset(
    {
        "script_execution_result",
        "update_apply_result",
        "command_result",
        "backup_result",
        "cloud_backup_result",
        "offsite_cloud_result",
        # 27.8: a cleanup closes only its own host's queued run.
        "package_cleanup_result",
    }
)


class WebSocketSecurityManager:
    """Manages security for WebSocket communications between agents and server."""

    def __init__(self):
        self.config = get_config()
        # In-memory store for connection tokens (in production, use Redis)
        self.active_connections: Dict[str, Dict[str, Any]] = {}
        self.connection_attempts: Dict[str, list] = {}
        self._cleanup_expired_connections()

    def generate_connection_token(
        self, agent_hostname: str, client_ip: str, host_id: Optional[str] = None
    ) -> str:
        """
        Generate a secure connection token for WebSocket authentication.

        Args:
            agent_hostname: The hostname of the connecting agent
            client_ip: IP address of the connecting agent
            host_id: The host the request PROVED it is (host token, and its
                agent key where one is on record), or None; a session may act
                as a key-enrolled host only with a token naming it
                (security/session_binding.py)

        Returns:
            Base64 encoded connection token
        """
        # Generate unique connection ID
        connection_id = secrets.token_urlsafe(32)
        timestamp = int(time.time())

        # Create token payload
        payload = {
            "connection_id": connection_id,
            "hostname": agent_hostname,
            "client_ip": client_ip,
            "timestamp": timestamp,
            "expires": timestamp + 3600,  # 1 hour expiry
            "host_id": str(host_id) if host_id else None,
        }

        # Sign the payload
        secret_key = self.config.get("security", {}).get(
            "jwt_secret", "fallback_secret"
        )
        payload_json = json.dumps(payload, sort_keys=True)
        signature = hmac.new(
            secret_key.encode(), payload_json.encode(), hashlib.sha256
        ).hexdigest()

        # Create final token
        token_data = {"payload": payload, "signature": signature}

        # Store connection info
        self.active_connections[connection_id] = {
            "hostname": agent_hostname,
            "client_ip": client_ip,
            "created_at": timestamp,
            "last_activity": timestamp,
            "authenticated": False,
        }

        # Encode as base64
        token_bytes = json.dumps(token_data).encode()
        return base64.b64encode(token_bytes).decode()

    @staticmethod
    def token_host_id(token: Optional[str]) -> Optional[str]:
        """The host a token was issued to (None: none proven, or unreadable).

        Reads the payload only: call it on a token validate_connection_token
        has accepted, whose signature covers this field."""
        try:
            token_data = json.loads(base64.b64decode((token or "").encode()))
            host_id = token_data.get("payload", {}).get("host_id")
        except (ValueError, TypeError, AttributeError):
            return None
        return str(host_id) if host_id else None

    def validate_connection_token(
        self, token: str, client_ip: str
    ) -> Tuple[bool, Optional[str], str]:
        """
        Validate a WebSocket connection token.

        Args:
            token: Base64 encoded connection token
            client_ip: Current client IP address

        Returns:
            Tuple of (is_valid, connection_id, error_message)
        """
        try:
            # Decode token
            token_bytes = base64.b64decode(token.encode())
            token_data = json.loads(token_bytes)

            payload = token_data.get("payload", {})
            signature = token_data.get("signature", "")

            # Validate signature
            secret_key = self.config.get("security", {}).get(
                "jwt_secret", "fallback_secret"
            )
            payload_json = json.dumps(payload, sort_keys=True)
            expected_signature = hmac.new(
                secret_key.encode(), payload_json.encode(), hashlib.sha256
            ).hexdigest()

            if not hmac.compare_digest(signature, expected_signature):
                logger.warning(
                    "Invalid token signature from IP",
                    extra={"client_ip": sanitize_log(client_ip)},
                )
                return False, None, _("Invalid token signature")

            # Check expiration
            current_time = int(time.time())
            if current_time > payload.get("expires", 0):
                logger.info(
                    "Expired token from IP",
                    extra={"client_ip": sanitize_log(client_ip)},
                )
                return False, None, _("Token expired")

            # Check IP consistency (allow some flexibility for NAT/proxy scenarios)
            token_ip = payload.get("client_ip", "")
            if token_ip != client_ip:
                logger.info("IP mismatch detected (common with NAT/proxy scenarios)")
                # Don't fail here, just log for monitoring

            connection_id = payload.get("connection_id", "")
            if connection_id in self.active_connections:
                self.active_connections[connection_id]["last_activity"] = current_time
                self.active_connections[connection_id]["authenticated"] = True

            # Clean up expired connections periodically
            self._cleanup_expired_connections()

            return True, connection_id, "Token valid"

        except (KeyError, ValueError):  # ValueError catches JSONDecodeError (subclass)
            logger.warning(  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
                "Malformed token from IP ", extra={"client_ip": sanitize_log(client_ip)}
            )
            return False, None, _("Malformed token")

    @staticmethod
    def _timestamp_error(message: Dict[str, Any], message_type: str) -> str:
        """Why a message's timestamp is refused, or "" when it is fine.

        Every message but a script result carries a timestamp that must parse;
        results of work the server sent skip only the age limit (see
        LATE_RESULT_TYPES).  The limit is 30 minutes (increased tolerance for
        inventory messages after host approval)."""
        try:
            msg_timestamp = datetime.fromisoformat(
                message["timestamp"].replace("Z", "+00:00")
            )
            time_diff = abs(
                (datetime.now(timezone.utc) - msg_timestamp).total_seconds()
            )
        except (ValueError, AttributeError, TypeError):
            return f"Invalid timestamp format in {message_type} message"
        if time_diff > 1800 and message_type not in LATE_RESULT_TYPES:
            return (
                f"Message timestamp too old ({int(time_diff)}s) in "
                f"{message_type} message"
            )
        return ""

    @staticmethod
    def _shape_error(message: Any) -> str:
        """Why a decoded frame is not a message at all, or "" when its shape
        is right.  An agent can send any JSON value: a list, a number, a
        message_type or message_id that is not text (found by the fuzz suite,
        ROADMAP 28.7: each crashed the check into the generic error handler,
        which confirmed nothing, so the agent sent it again)."""
        if not isinstance(message, dict):
            return "A message must be a JSON object"
        if not isinstance(message.get("message_type", ""), str):
            return "The message_type of a message must be text"
        if not isinstance(message.get("message_id", ""), str):
            return "The message_id of a message must be text"
        if not isinstance(message.get("data", {}), (dict, type(None))):
            return "The data of a message must be a JSON object"
        return ""

    def validate_message_integrity(
        self, message: Dict[str, Any], connection_id: str
    ) -> Tuple[bool, str]:
        """
        Validate the integrity of a WebSocket message.

        Args:
            message: The message dictionary
            connection_id: ID of the connection

        Returns:
            Tuple of (is_valid, error_reason) - error_reason is empty string if valid
        """
        shape_error = self._shape_error(message)
        if shape_error:
            logger.warning(
                LOG_MSG_FROM_CONNECTION,
                sanitize_log(shape_error),
                sanitize_log(connection_id),
            )
            return False, shape_error
        # Check required fields - script_execution_result messages have different format
        message_type = message.get("message_type", "")
        if message_type == "script_execution_result":
            # Script execution results only require message_type and execution_id
            required_fields = ["message_type", "execution_id"]
        else:
            # Standard messages require message_type, message_id, and timestamp
            required_fields = ["message_type", "message_id", "timestamp"]

        for field in required_fields:
            if field not in message:
                error_msg = (
                    f"Missing required field '{field}' in {message_type} message"
                )
                logger.warning(
                    LOG_MSG_FROM_CONNECTION,
                    sanitize_log(error_msg),
                    sanitize_log(connection_id),
                )
                return False, error_msg

        # Validate timestamp (should be within last 30 minutes to handle post-approval scenarios)
        if message_type != "script_execution_result":
            error_msg = self._timestamp_error(message, message_type)
            if error_msg:
                logger.warning(
                    LOG_MSG_FROM_CONNECTION,
                    sanitize_log(error_msg),
                    sanitize_log(connection_id),
                )
                return False, error_msg

        # Validate message ID format (should be UUID-like)
        # Script execution results use execution_id instead of message_id
        if message_type != "script_execution_result":
            message_id = message.get("message_id", "")
            if len(message_id) < 20 or not message_id.replace("-", "").isalnum():
                error_msg = f"Invalid message_id format '{message_id[:20]}...' in {message_type} message"
                logger.warning(
                    LOG_MSG_FROM_CONNECTION,
                    sanitize_log(error_msg),
                    sanitize_log(connection_id),
                )
                return False, error_msg

        # Update connection activity
        if connection_id in self.active_connections:
            self.active_connections[connection_id]["last_activity"] = int(time.time())

        return True, ""

    # -- connection limit (Phase 22.2) -----------------------------------------
    #
    # Keyed on WHO is connecting: a verified host ("host:<id>") gets its own
    # allowance; only an agent with no identity yet (first registration, an
    # agent older than 22.2) is counted by address ("ip:<address>"), with an
    # allowance big enough for an office behind one NAT address.  It used to
    # be 20 per IP per 15 minutes for everyone: agent 21 behind a NAT was
    # locked out, and every refused agent was told to come back in exactly
    # 900 s, so they all did at once.

    def connection_limits(self) -> Dict[str, int]:
        """``per_host``, ``per_address`` and ``window_seconds``, from
        ``security.agent_connection_limits`` (every key optional)."""
        defaults = {"per_host": 30, "per_address": 600, "window_seconds": 900}
        raw = (self.config.get("security") or {}).get("agent_connection_limits")
        limits = dict(defaults)
        if isinstance(raw, dict):
            for key, default in defaults.items():
                try:
                    limits[key] = max(1, int(raw.get(key, default)))
                except (TypeError, ValueError):
                    limits[key] = default
        return limits

    def _recent(self, key: str, window: int) -> list:
        current_time = time.time()
        attempts = [
            attempt
            for attempt in self.connection_attempts.get(key, [])
            if current_time - attempt < window
        ]
        if attempts:
            self.connection_attempts[key] = attempts
        else:
            self.connection_attempts.pop(key, None)  # never grows without bound
        return attempts

    def is_connection_rate_limited(self, key: str, limit: Optional[int] = None) -> bool:
        """Has ``key`` used up its connection attempts for the window?"""
        limits = self.connection_limits()
        limit = limit if limit is not None else limits["per_address"]
        attempts = self._recent(key, limits["window_seconds"])
        if len(attempts) >= limit:
            logger.warning(
                "Rate limiting agent connection attempts: %s", sanitize_log(key)
            )  # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure
            return True
        return False

    def retry_after(self, key: str) -> int:
        """Seconds until ``key`` may try again: until its oldest attempt in
        the window expires, plus jitter so a refused crowd spreads out."""
        window = self.connection_limits()["window_seconds"]
        attempts = self._recent(key, window)
        wait = window - (time.time() - min(attempts)) if attempts else 30
        return int(max(30, wait) + secrets.randbelow(60))

    def record_connection_attempt(self, key: str) -> None:
        """Record a connection attempt for rate limiting."""
        self.connection_attempts.setdefault(key, []).append(time.time())

    def cleanup_stale_connections(self) -> None:
        """Clean up stale connection records."""
        current_time = int(time.time())
        stale_connections = []

        for conn_id, conn_info in self.active_connections.items():
            # Remove connections inactive for more than 2 hours
            if current_time - conn_info["last_activity"] > 7200:
                stale_connections.append(conn_id)

        for conn_id in stale_connections:
            del self.active_connections[conn_id]
            logger.info("Cleaned up stale connection: %s", conn_id)

    def _cleanup_expired_connections(self):
        """Remove expired connections from memory."""
        current_time = int(time.time())
        expired_connections = []

        for conn_id, conn_info in self.active_connections.items():
            # Remove connections older than 2 hours
            if current_time - conn_info["created_at"] > 7200:
                expired_connections.append(conn_id)

        for conn_id in expired_connections:
            del self.active_connections[conn_id]

        # Also clean up old connection attempts
        cutoff_time = current_time - 3600  # 1 hour
        for client_ip in list(self.connection_attempts):  # noqa: FURB152  # NOSONAR
            self.connection_attempts[client_ip] = [
                timestamp
                for timestamp in self.connection_attempts[client_ip]
                if timestamp > cutoff_time
            ]
            if not self.connection_attempts[client_ip]:
                del self.connection_attempts[client_ip]

    def get_connection_stats(self) -> Dict[str, Any]:
        """Get statistics about active connections."""
        current_time = int(time.time())
        active_count = 0
        authenticated_count = 0

        for conn_info in self.active_connections.values():
            if (
                current_time - conn_info["last_activity"] < 300
            ):  # Active in last 5 minutes
                active_count += 1
                if conn_info.get("authenticated", False):
                    authenticated_count += 1

        return {
            "total_connections": len(self.active_connections),
            "active_connections": active_count,
            "authenticated_connections": authenticated_count,
            "connection_attempts_tracked": len(self.connection_attempts),
        }


class MessageEncryption:
    """Handles message encryption for sensitive communications."""

    def __init__(self):
        self.config = get_config()

    def encrypt_sensitive_data(self, data: Dict[str, Any]) -> str:
        """
        Encrypt sensitive data in messages (like configuration updates).

        Args:
            data: Dictionary containing sensitive data

        Returns:
            Encrypted data as base64 string
        """
        # In production, use proper AES encryption
        # For now, using simple base64 encoding with HMAC for demonstration
        secret_key = self.config.get("security", {}).get(
            "jwt_secret", "fallback_secret"
        )

        # Convert data to JSON
        data_json = json.dumps(data, sort_keys=True)

        # Create HMAC for integrity
        signature = hmac.new(
            secret_key.encode(), data_json.encode(), hashlib.sha256
        ).hexdigest()

        # Combine data and signature
        encrypted_payload = {
            "data": data_json,
            "signature": signature,
            "timestamp": int(time.time()),
        }

        # Encode as base64
        encrypted_bytes = json.dumps(encrypted_payload).encode()
        return base64.b64encode(encrypted_bytes).decode()

    def decrypt_sensitive_data(
        self, encrypted_data: str
    ) -> Tuple[bool, Optional[Dict[str, Any]], str]:
        """
        Decrypt sensitive data from messages.

        Args:
            encrypted_data: Base64 encoded encrypted data

        Returns:
            Tuple of (success, decrypted_data, error_message)
        """
        try:
            # Decode from base64
            encrypted_bytes = base64.b64decode(encrypted_data.encode())
            encrypted_payload = json.loads(encrypted_bytes)

            data_json = encrypted_payload.get("data", "")
            signature = encrypted_payload.get("signature", "")
            timestamp = encrypted_payload.get("timestamp", 0)

            # Check age (max 1 hour)
            current_time = int(time.time())
            if current_time - timestamp > 3600:
                return False, None, _("Encrypted data expired")

            # Verify signature
            secret_key = self.config.get("security", {}).get(
                "jwt_secret", "fallback_secret"
            )
            expected_signature = hmac.new(
                secret_key.encode(), data_json.encode(), hashlib.sha256
            ).hexdigest()

            if not hmac.compare_digest(signature, expected_signature):
                return False, None, _("Invalid signature")

            # Parse decrypted data
            data = json.loads(data_json)
            return True, data, "Decryption successful"

        except (KeyError, ValueError):  # ValueError catches JSONDecodeError (subclass)
            return False, None, _("Decryption failed")


# Global instances
websocket_security = WebSocketSecurityManager()
message_encryption = MessageEncryption()
