# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""OTLP export over verified TLS, a Grafana setting (ROADMAP 28.4, Bryan's
decision of 2026-12-18).  Off by default so a plaintext receiver keeps
getting metrics; when on, the deploy request carries it to the engine."""

import datetime as dt
from unittest.mock import MagicMock, patch

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pydantic import ValidationError

from backend.api.grafana_integration import GrafanaIntegrationRequest, check_ca_pem
from backend.persistence.models import GrafanaIntegrationSettings
from backend.services import observability_shim


def _ca_pem() -> str:
    key = ec.generate_private_key(ec.SECP384R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "otlp-ca")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


def test_tls_is_off_by_default():
    assert GrafanaIntegrationSettings().to_dict()["otlp_tls"] is False
    request = GrafanaIntegrationRequest(enabled=True, use_managed_server=True)
    assert request.otlp_tls is None and request.otlp_ca_pem is None


def test_a_pem_ca_is_accepted_and_empty_clears_it():
    pem = _ca_pem()
    assert check_ca_pem(pem) == pem.strip() + "\n"
    assert check_ca_pem("  ") == ""
    assert check_ca_pem(None) is None


@pytest.mark.parametrize("bad", ["not a certificate", "-----BEGIN CERTIFICATE-----"])
def test_a_ca_that_is_not_pem_is_refused(bad):
    with pytest.raises(ValidationError):
        GrafanaIntegrationRequest(
            enabled=True, use_managed_server=True, otlp_tls=True, otlp_ca_pem=bad
        )


def test_a_huge_ca_is_refused():
    with pytest.raises(ValueError):
        check_ca_pem("x" * 70000)


def test_the_deploy_request_carries_the_tls_setting():
    engine = MagicMock()
    host = MagicMock(id="h1")
    with patch.object(
        observability_shim, "_engine_or_none", return_value=engine
    ), patch.object(
        observability_shim, "_detect_otel_platform", return_value="linux_apt"
    ), patch(
        "backend.services.proplus_dispatch.enqueue_apply_plan", return_value="m1"
    ):
        result = observability_shim.try_engine_otel_deploy(
            host, "https://g:3000", MagicMock(), otlp_tls=True, otlp_ca_pem="PEM"
        )
    assert result == "m1"
    engine.OtelMultiPlatformDeployRequest.assert_called_once_with(
        platform="linux_apt",
        grafana_url="https://g:3000",
        otlp_tls=True,
        otlp_ca_pem="PEM",
    )
