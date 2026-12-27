# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Exception handlers module for the SysManage server.

This module provides exception handlers for FastAPI to ensure CORS headers
are properly set on error responses.
"""

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend.i18n import _
from backend.persistence import pool_watch
from backend.services.agent_capability_service import UnsupportedCapabilityError
from backend.services.platform_refusal import PlatformRefusal
from backend.services.vault_service import VaultError
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.startup.exceptions")

# Log message format constant for request debugging
LOG_MSG_REQUEST_METHOD_HEADERS = "Request method: %s, Headers: %s"

# How long a client is told to wait when every database connection is busy.
POOL_BUSY_RETRY_AFTER_SECONDS = 5

# Headers whose values are credentials.  They were logged in full on every
# error, which put bearer tokens and session cookies in the server log.
_SECRET_HEADERS = frozenset(
    {"authorization", "cookie", "set-cookie", "x-api-key", "proxy-authorization"}
)


def without_inputs(errors) -> list:
    """Validation errors with the submitted values left out."""
    return [
        {key: value for key, value in error.items() if key != "input"}
        for error in errors
    ]


def _safe_headers(request: Request) -> dict:
    """The request's headers with every credential value redacted."""
    return {
        name: ("[redacted]" if name.lower() in _SECRET_HEADERS else value)
        for name, value in request.headers.items()
    }


def _allow_origin(response: JSONResponse, request_origin, origins: list) -> bool:
    """Add the CORS headers to an error response when ``request_origin`` is
    an allowed one; True when it was."""
    if not request_origin or request_origin not in origins:
        return False
    response.headers["Access-Control-Allow-Origin"] = request_origin
    response.headers["Access-Control-Allow-Credentials"] = "true"
    response.headers["Access-Control-Expose-Headers"] = "Authorization"
    return True


async def vault_error_response(
    request: Request, error_name: str, transient: bool, origins: list
) -> JSONResponse:
    """ROADMAP 28.5: an OpenBAO error no route caught.  It was a bare 500
    "An unexpected error occurred"; when OpenBAO is unreachable or sealed
    the answer now says so and who can fix it (503), else that the secret
    store could not complete the request (503 when transient, else 502).
    The error's own text can carry an OpenBAO path or response, so only its
    class name is logged and none of it is returned."""
    from fastapi.concurrency import run_in_threadpool  # noqa: PLC0415

    from backend.services import openbao_health  # noqa: PLC0415

    detail = await run_in_threadpool(openbao_health.outage_detail)
    logger.warning(
        "OpenBAO error on %s %s (%s; outage: %s)",
        request.method,
        request.url.path,
        error_name,
        "yes" if detail else "no",
    )
    unavailable = bool(detail) or transient
    if not detail:
        detail = _("The secret store (OpenBAO) could not complete this request.")
    reason = "secret_store_unavailable" if unavailable else "secret_store_error"
    response = JSONResponse(
        status_code=503 if unavailable else 502,
        content={"detail": detail, "reason": reason},
    )
    _allow_origin(response, request.headers.get("origin"), origins)
    return response


def register_exception_handlers(app: FastAPI, origins: list):
    """
    Register exception handlers for the FastAPI application.

    Args:
        app: The FastAPI application instance
        origins: List of allowed CORS origins
    """
    logger.info("=== REGISTERING EXCEPTION HANDLERS ===")

    @app.exception_handler(UnsupportedCapabilityError)
    async def unsupported_capability_handler(
        request: Request, exc: UnsupportedCapabilityError
    ):
        """Phase 19: the target agent advertises it cannot run this command.

        409 rather than 400 or 501: the request is well-formed and the command
        is one this server supports -- it conflicts with the STATE of that
        particular host.  A 4xx also matters because this is not a bug to
        retry; the answer will be the same until the agent is replaced with a
        fuller build.
        """
        logger.info(
            "Refused '%s' for %s -- agent advertises a reduced capability set",
            exc.command_type,
            exc.hostname or "unknown host",
        )
        response = JSONResponse(
            status_code=409,
            content={
                "detail": str(exc),
                "command_type": exc.command_type,
                "reason": "unsupported_capability",
            },
        )
        # Same manual CORS treatment as the other error handlers -- a browser
        # cannot read the explanation without it, which would turn a clear
        # "not supported on this agent" into an opaque network error.
        _allow_origin(response, request.headers.get("origin"), origins)
        return response

    @app.exception_handler(PlatformRefusal)
    async def platform_refusal_handler(request: Request, exc: PlatformRefusal):
        """ROADMAP 28.16: the host's platform cannot carry out this change.

        409 like the capability refusal above: the request is well-formed,
        it conflicts with what this particular host is.  ``reason`` is a
        stable code the UI keys its label on; ``detail`` is translated.
        """
        logger.info(
            "Refused %s %s: %s (%s)",
            request.method,
            request.url.path,
            exc.reason,
            exc.platform or "unknown platform",
        )
        response = JSONResponse(status_code=409, content=exc.to_dict())
        _allow_origin(response, request.headers.get("origin"), origins)
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        """Handle HTTP exceptions and ensure CORS headers are included."""
        # A 4xx is the API answering as designed (401, 402, 404, 422 ...), so
        # it is one INFO line; only a 5xx raised as an HTTPException warns.
        # Logging every 4xx at WARNING with the full headers flooded CI (the
        # route walk refuses 800+ routes) and production logs alike.
        level = logger.warning if exc.status_code >= 500 else logger.info
        level(
            "HTTP Exception occurred - Status: %s, Detail: %s, %s %s",
            exc.status_code,
            exc.detail,
            request.method,
            request.url.path,
        )
        logger.debug(
            LOG_MSG_REQUEST_METHOD_HEADERS, request.method, _safe_headers(request)
        )

        # ``detail`` is for people and is in the request's language; a
        # ``reason`` set on the exception is a stable English code for the
        # UI and API clients to branch on (never translated).
        content = {"detail": exc.detail}
        reason = getattr(exc, "reason", None)
        if isinstance(reason, str) and reason:
            content["reason"] = reason
        response = JSONResponse(
            status_code=exc.status_code, content=content, headers=exc.headers
        )

        # Add CORS headers manually for error responses
        request_origin = request.headers.get("origin")
        logger.debug("Request origin: %s", request_origin)
        if _allow_origin(response, request_origin, origins):
            logger.debug("Adding CORS headers for origin: %s", request_origin)
        elif request_origin:
            # No Origin at all is a same-origin or non-browser call: normal.
            logger.warning("Origin %s not in allowed origins", request_origin)

        return response

    logger.info("HTTP exception handler registered")

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError):
        """422 without the submitted values (ROADMAP 28.5).  FastAPI's own
        answer echoed each invalid field's ``input``: a password refused by
        the policy, an API key or a token came back in the response body,
        where browser consoles, proxies and error reports keep it."""
        return JSONResponse(
            status_code=422,
            content={"detail": jsonable_encoder(without_inputs(exc.errors()))},
        )

    @app.exception_handler(PoolTimeoutError)
    async def pool_timeout_handler(request: Request, exc: PoolTimeoutError):
        """Every database connection stayed busy past the pool timeout
        (production 2026-12-05, a restart under load): a retryable 503 with
        Retry-After, never a 500, and the log names who held them."""
        pool_watch.log_holders(
            f"No database connection for {request.method} {request.url.path} "
            f"({exc})"
        )
        response = JSONResponse(
            status_code=503,
            content={
                "detail": _("The server is busy. Try again in a few seconds."),
                "reason": "database_busy",
            },
            headers={"Retry-After": str(POOL_BUSY_RETRY_AFTER_SECONDS)},
        )
        _allow_origin(response, request.headers.get("origin"), origins)
        return response

    @app.exception_handler(VaultError)
    async def vault_error_handler(request: Request, exc: VaultError):
        return await vault_error_response(
            request,
            type(exc).__name__,
            bool(getattr(exc, "transient", False)),
            origins,
        )

    @app.exception_handler(500)
    async def internal_server_error_handler(request: Request, exc: Exception):
        """Handle internal server errors and ensure CORS headers are included."""
        logger.error(
            "Internal Server Error occurred - Path: %s, Exception: %s",
            request.url.path,
            exc,
            exc_info=True,
        )
        logger.error(
            LOG_MSG_REQUEST_METHOD_HEADERS, request.method, _safe_headers(request)
        )
        logger.error("Exception type: %s", type(exc).__name__)
        logger.error("Exception args: %s", exc.args)

        response = JSONResponse(
            status_code=500, content={"detail": "Internal server error"}
        )

        # Add CORS headers manually for error responses
        request_origin = request.headers.get("origin")
        logger.debug("Request origin for 500 error: %s", request_origin)
        if _allow_origin(response, request_origin, origins):
            logger.debug("Adding CORS headers for 500 error origin: %s", request_origin)
        elif request_origin:
            logger.warning(
                "Origin %s not in allowed origins for 500 error", request_origin
            )

        return response

    logger.info("Internal server error handler registered")

    # Add a general exception handler for any unhandled exceptions
    @app.exception_handler(Exception)
    async def general_exception_handler(request: Request, exc: Exception):
        """Handle any unhandled exceptions."""
        logger.error(
            "Unhandled Exception occurred - Path: %s, Exception: %s",
            request.url.path,
            exc,
            exc_info=True,
        )
        logger.error(
            LOG_MSG_REQUEST_METHOD_HEADERS, request.method, _safe_headers(request)
        )
        logger.error("Exception type: %s", type(exc).__name__)
        logger.error("Exception args: %s", exc.args)

        response = JSONResponse(
            status_code=500, content={"detail": "An unexpected error occurred"}
        )

        # Add CORS headers manually for error responses
        request_origin = request.headers.get("origin")
        logger.debug("Request origin for general exception: %s", request_origin)
        if _allow_origin(response, request_origin, origins):
            logger.debug(
                "Adding CORS headers for general exception origin: %s", request_origin
            )

        return response

    logger.info("General exception handler registered")
    logger.info("=== EXCEPTION HANDLERS REGISTRATION COMPLETE ===")
