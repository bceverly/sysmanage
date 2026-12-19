# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Plugin bundle serving endpoint.

Serves Pro+ frontend plugin JavaScript bundles to the browser.
Plugin bundles are IIFE scripts that register themselves with
the host application's plugin system.
"""

import glob
import os
from typing import List

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from backend.auth.auth_bearer import get_current_user
from backend.utils.verbosity_logger import get_logger

logger = get_logger("backend.api.plugin_bundle")

router = APIRouter()

# Error message constants
_INVALID_BUNDLE_FILENAME_MSG = "Invalid bundle filename"

# Default directory where plugin bundles are stored
DEFAULT_MODULES_PATH = "/var/lib/sysmanage/modules"


class PluginBundleListResponse(BaseModel):
    """Response listing available plugin bundle URLs."""

    bundles: List[str]


def _get_modules_path() -> str:
    """Get the configured modules path."""
    from backend.config.config import get_config

    config = get_config()
    license_config = config.get("license", {})
    return license_config.get("modules_path", DEFAULT_MODULES_PATH)


@router.get(
    "/plugins/bundles",
    response_model=PluginBundleListResponse,
)
def list_plugin_bundles(
    _current_user: dict = Depends(get_current_user),
):
    """
    List available plugin bundles.

    Returns URLs for each available plugin JS bundle that the
    frontend should load. Dynamically discovers all *-plugin.iife.js
    files in the modules directory.
    """
    modules_path = _get_modules_path()

    bundles: List[str] = []
    pattern = os.path.join(modules_path, "*-plugin.iife.js")
    for bundle_path in sorted(glob.glob(pattern)):
        filename = os.path.basename(bundle_path)
        # Self-referential URL must use the canonical versioned path -- the
        # deprecated /api alias was retired with the API-version bridge, so the
        # bundle-serving route only answers under /api/v1.
        # The file's size and time in the URL: a bundle replaced while the
        # server runs (an engine update; no restart needed) is a new URL, so
        # the browser fetches it on its next load whatever it has cached.
        try:
            stat = os.stat(bundle_path)
            version = f"?v={int(stat.st_mtime)}-{stat.st_size}"
        except OSError:
            version = ""
        bundles.append(f"/api/v1/plugins/bundle/{filename}{version}")

    return PluginBundleListResponse(bundles=bundles)


@router.get("/plugins/bundle/{filename}")
def get_plugin_bundle(
    filename: str,
    _current_user: dict = Depends(get_current_user),
):
    """
    Serve a specific plugin bundle file.

    Only serves files with a .js extension from the modules directory.
    """
    # Security: only allow .js files, no path traversal characters
    if not filename.endswith(".js") or "/" in filename or "\\" in filename:
        return JSONResponse(
            status_code=400,
            content={"error": _INVALID_BUNDLE_FILENAME_MSG},
        )

    # Additional check: reject any path traversal attempts
    if ".." in filename:
        return JSONResponse(
            status_code=400,
            content={"error": _INVALID_BUNDLE_FILENAME_MSG},
        )

    modules_path = _get_modules_path()

    # Resolve the real paths to prevent path traversal attacks
    # This handles symlinks and normalizes the path
    real_modules_path = os.path.realpath(modules_path)
    bundle_path = os.path.realpath(os.path.join(modules_path, filename))

    # Security: ensure the resolved path is within the modules directory
    if not bundle_path.startswith(real_modules_path + os.sep):
        logger.warning(
            "Path traversal attempt detected: %s resolved to %s",
            filename,
            bundle_path,
        )
        return JSONResponse(
            status_code=400,
            content={"error": _INVALID_BUNDLE_FILENAME_MSG},
        )

    if not os.path.isfile(bundle_path):
        return JSONResponse(
            status_code=404,
            content={"error": "Plugin bundle not found"},
        )

    return FileResponse(
        bundle_path,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )
