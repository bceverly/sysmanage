# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Flexible logging utility for SysManage.

Provides granular logging control with pipe-separated level configuration.
Supports custom formats and selective level filtering.
"""

import logging
from typing import Set

from backend.config.config import get_log_format, get_log_levels
from backend.utils.logging_formatter import UTCTimestampFormatter

_STANDARD_LEVELS = (
    logging.DEBUG,
    logging.INFO,
    logging.WARNING,
    logging.ERROR,
    logging.CRITICAL,
)


def sanitize_log(value) -> str:
    """Sanitize a value for safe logging by stripping control chars (CWE-117).

    Implementation note -- this MUST use explicit chained ``str.replace``
    rather than ``re.sub``: CodeQL's ``py/log-injection`` rule
    recognises ``str.replace('\\n', ...)`` / ``str.replace('\\r', ...)``
    as sanitizers via its built-in data-flow heuristics, but does NOT
    recognize ``re.sub`` even when the regex matches the same control
    characters.  An earlier ``re.sub``-based implementation left every
    call site here flagged as ``py/log-injection`` because CodeQL
    treated this function as opaque.  Keep the chain; do not refactor
    to a regex without re-testing the alert count.
    """
    # Stripping \r and \n covers both standard CRLF log-line injection
    # and bare-LF injection.  \t included because it's commonly used to
    # forge field boundaries in tab-delimited log formats.  Other
    # control chars (form-feed, vertical-tab, NUL) are rare in user
    # input and aren't part of the rule's sanitizer pattern.
    return str(value).replace("\r", "").replace("\n", "").replace("\t", "")


class FlexibleLogger:
    """
    Logger that supports granular level filtering with pipe-separated configuration.

    Examples:
    - "INFO" - INFO and everything more severe (one level is a threshold, as
      in the standard library and the packaged sysmanage.yaml comment; a bare
      "INFO" used to mean INFO alone, which silently dropped every warning
      and error on installs whose config says ``level: "INFO"`` -- that hid
      a real bug, 2026-12-22)
    - "DEBUG" - everything
    - "INFO|ERROR" - Only info and error messages
    - "WARNING|ERROR|CRITICAL" - Only warnings, errors, and critical messages
    - "INFO|WARNING|ERROR|CRITICAL" - Standard operational logging
    """

    def __init__(self, name: str):
        """Initialize flexible logger."""
        self.logger = logging.getLogger(name)
        self.name = name

        # Parse enabled levels from config
        self.enabled_levels = self._parse_enabled_levels()

        # Configure logger if not already done
        if not self.logger.handlers:
            handler = logging.StreamHandler()
            log_format = get_log_format()
            handler.setFormatter(UTCTimestampFormatter(log_format))
            self.logger.addHandler(handler)
            self.logger.setLevel(
                logging.DEBUG
            )  # Let our filtering logic control output

    def _parse_enabled_levels(self) -> Set[int]:
        """Parse the configured level into a set of logging constants: one
        level is a threshold, a pipe-separated list an explicit set."""
        try:
            level_config = get_log_levels()
            if "|" not in level_config:
                # One level: that level and everything more severe.
                threshold = getattr(logging, level_config.strip().upper(), None)
                if isinstance(threshold, int):
                    return {lvl for lvl in _STANDARD_LEVELS if lvl >= threshold}
            enabled_levels = set()

            # Split by pipe and parse each level
            for level_name in level_config.split("|"):
                level_name = level_name.strip().upper()
                if hasattr(logging, level_name):
                    enabled_levels.add(getattr(logging, level_name))

            return enabled_levels
        except (KeyError, AttributeError, ValueError):
            # Default fallback to standard operational logging
            return {logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL}

    def _should_log(self, level: int) -> bool:
        """Check if message should be logged based on configured levels."""
        return level in self.enabled_levels

    def debug(self, msg: str, *args, **kwargs):
        """Log debug message if verbosity allows."""
        if self._should_log(logging.DEBUG):
            self.logger.debug(msg, *args, **kwargs)

    def info(self, msg: str, *args, **kwargs):
        """Log info message if verbosity allows."""
        if self._should_log(logging.INFO):
            self.logger.info(msg, *args, **kwargs)

    def warning(self, msg: str, *args, **kwargs):
        """Log warning message if verbosity allows."""
        if self._should_log(logging.WARNING):
            self.logger.warning(msg, *args, **kwargs)

    def error(self, msg: str, *args, **kwargs):
        """Log error message if verbosity allows."""
        if self._should_log(logging.ERROR):
            self.logger.error(msg, *args, **kwargs)

    def exception(self, msg: str, *args, **kwargs):
        """Log an error message with exception traceback if verbosity allows.

        Mirrors ``logging.Logger.exception``: emitted at ERROR level with the
        active traceback attached.  Provided so call sites can use
        ``logger.exception(...)`` uniformly whether the underlying logger is a
        stdlib ``Logger`` or this wrapper.
        """
        if self._should_log(logging.ERROR):
            self.logger.exception(msg, *args, **kwargs)

    def critical(self, msg: str, *args, **kwargs):
        """Log critical message if verbosity allows."""
        if self._should_log(logging.CRITICAL):
            self.logger.critical(msg, *args, **kwargs)


def get_logger(name: str) -> FlexibleLogger:
    """Get a flexible logger instance with granular level control."""
    return FlexibleLogger(name)
