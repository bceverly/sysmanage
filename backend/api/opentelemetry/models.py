# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Pydantic models for OpenTelemetry API endpoints.
"""

from typing import Optional

from pydantic import BaseModel


class OpenTelemetryEligibilityResponse(BaseModel):
    """Response model for OpenTelemetry eligibility check."""

    eligible: bool
    has_permission: bool  # User has DEPLOY_OPENTELEMETRY role
    grafana_enabled: bool
    opentelemetry_installed: bool
    agent_privileged: bool
    error_message: Optional[str] = None
    # ROADMAP 28.16 G8: the first reason the host is not eligible, as a
    # stable code the UI translates for a disabled button's tooltip --
    # permission_denied, unsupported_platform, engine_not_loaded,
    # already_installed, grafana_disabled or not_privileged.  None when
    # eligible.
    reason: Optional[str] = None
    os_supported: bool = True
    engine_loaded: bool = True


class OpenTelemetryDeployResponse(BaseModel):
    """Response model for OpenTelemetry deployment request."""

    success: bool
    message: str


class OpenTelemetryStatusResponse(BaseModel):
    """Response model for OpenTelemetry status check."""

    deployed: bool
    service_status: str  # "running", "stopped", "unknown"
    grafana_url: Optional[str] = None
    grafana_configured: bool


class OpenTelemetryCoverageResponse(BaseModel):
    """Response model for OpenTelemetry coverage statistics."""

    total_hosts: int
    hosts_with_opentelemetry: int
    hosts_without_opentelemetry: int
    coverage_percentage: float
