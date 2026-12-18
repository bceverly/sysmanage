# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Tests for backend/telemetry/otel_config.py module.
Tests OpenTelemetry configuration and setup.
"""

import os
from unittest.mock import MagicMock, patch


class TestIsTelemetryEnabled:
    """Tests for is_telemetry_enabled function."""

    @patch.dict(os.environ, {"OTEL_ENABLED": "true"})
    @patch("backend.telemetry.otel_config.TELEMETRY_AVAILABLE", True)
    def test_enabled_when_env_true(self):
        """Test returns True when OTEL_ENABLED is true."""
        from backend.telemetry.otel_config import is_telemetry_enabled

        assert is_telemetry_enabled() is True

    @patch.dict(os.environ, {"OTEL_ENABLED": "1"})
    @patch("backend.telemetry.otel_config.TELEMETRY_AVAILABLE", True)
    def test_enabled_when_env_is_one(self):
        """Test returns True when OTEL_ENABLED is 1."""
        from backend.telemetry.otel_config import is_telemetry_enabled

        assert is_telemetry_enabled() is True

    @patch.dict(os.environ, {"OTEL_ENABLED": "yes"})
    @patch("backend.telemetry.otel_config.TELEMETRY_AVAILABLE", True)
    def test_enabled_when_env_yes(self):
        """Test returns True when OTEL_ENABLED is yes."""
        from backend.telemetry.otel_config import is_telemetry_enabled

        assert is_telemetry_enabled() is True

    @patch.dict(os.environ, {"OTEL_ENABLED": "false"})
    @patch("backend.telemetry.otel_config.TELEMETRY_AVAILABLE", True)
    def test_disabled_when_env_false(self):
        """Test returns False when OTEL_ENABLED is false."""
        from backend.telemetry.otel_config import is_telemetry_enabled

        assert is_telemetry_enabled() is False

    @patch.dict(os.environ, {"OTEL_ENABLED": "0"})
    @patch("backend.telemetry.otel_config.TELEMETRY_AVAILABLE", True)
    def test_disabled_when_env_zero(self):
        """Test returns False when OTEL_ENABLED is 0."""
        from backend.telemetry.otel_config import is_telemetry_enabled

        assert is_telemetry_enabled() is False

    @patch.dict(os.environ, {}, clear=True)
    @patch("backend.telemetry.otel_config.TELEMETRY_AVAILABLE", True)
    def test_off_by_default(self):
        """Off unless asked for: a fresh install has no collector (2026-10-15)."""
        from backend.telemetry import otel_config

        with patch.object(otel_config, "_telemetry_config", return_value={}):
            assert otel_config.is_telemetry_enabled() is False

    @patch.dict(os.environ, {}, clear=True)
    @patch("backend.telemetry.otel_config.TELEMETRY_AVAILABLE", True)
    def test_sysmanage_yaml_turns_it_on_and_the_environment_wins(self):
        from backend.telemetry import otel_config

        with patch.object(
            otel_config, "_telemetry_config", return_value={"enabled": True}
        ):
            assert otel_config.is_telemetry_enabled() is True
            with patch.dict(os.environ, {"OTEL_ENABLED": "false"}):
                assert otel_config.is_telemetry_enabled() is False


class TestTelemetrySettings:
    """Where telemetry goes when it is on."""

    @patch.dict(os.environ, {}, clear=True)
    def test_no_assumed_collector_and_loopback_metrics(self):
        from backend.telemetry import otel_config

        with patch.object(otel_config, "_telemetry_config", return_value={}):
            assert otel_config.telemetry_settings() == {
                "otlp_endpoint": None,
                "prometheus_addr": "127.0.0.1",
                "prometheus_port": 9090,
            }

    @patch.dict(
        os.environ,
        {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4317"},
        clear=True,
    )
    def test_yaml_values_and_environment_precedence(self):
        from backend.telemetry import otel_config

        section = {
            "otlp_endpoint": "http://yaml:4317",
            "prometheus_addr": "0.0.0.0",  # nosec B104  # an operator's explicit choice
            "prometheus_port": 9464,
        }
        with patch.object(otel_config, "_telemetry_config", return_value=section):
            assert otel_config.telemetry_settings() == {
                "otlp_endpoint": "http://collector:4317",
                "prometheus_addr": "0.0.0.0",  # nosec B104
                "prometheus_port": 9464,
            }

    @patch.dict(os.environ, {"OTEL_ENABLED": "true"})
    @patch("backend.telemetry.otel_config.TELEMETRY_AVAILABLE", False)
    def test_disabled_when_packages_unavailable(self):
        """Test returns False when telemetry packages not available."""
        from backend.telemetry.otel_config import is_telemetry_enabled

        assert is_telemetry_enabled() is False


class TestSetupTelemetry:
    """Tests for setup_telemetry function."""

    @patch("backend.telemetry.otel_config.is_telemetry_enabled")
    def test_setup_does_nothing_when_disabled(self, mock_enabled):
        """Test setup returns early when telemetry disabled."""
        from backend.telemetry.otel_config import setup_telemetry

        mock_enabled.return_value = False
        mock_app = MagicMock()

        setup_telemetry(mock_app)

        # Should return without setting up anything


class TestGetTracer:
    """Tests for get_tracer function."""

    @patch("backend.telemetry.otel_config.trace", None)
    def test_get_tracer_returns_none_when_unavailable(self):
        """Test get_tracer returns None when trace module unavailable."""
        from backend.telemetry.otel_config import get_tracer

        result = get_tracer("test")

        assert result is None


class TestGetMeter:
    """Tests for get_meter function."""

    @patch("backend.telemetry.otel_config.metrics", None)
    def test_get_meter_returns_none_when_unavailable(self):
        """Test get_meter returns None when metrics module unavailable."""
        from backend.telemetry.otel_config import get_meter

        result = get_meter("test")

        assert result is None


class TestOtlpExporterIsIndependentlyOptional:
    """The OTLP exporters must be optional SEPARATELY from the rest of the stack.

    opentelemetry-exporter-otlp pulls grpcio, a compiled package with no build on
    some platforms; the OpenBSD port omits it deliberately (see
    installer/openbsd/build-libs.sh).  These imports used to live in the same try
    block as the API, SDK, instrumentation and Prometheus exporter, so that one
    missing optional exporter silently disabled ALL telemetry -- Prometheus
    metrics and every instrumentation went dark on a platform where those
    packages were installed and working.  If someone merges the two try blocks
    again, these tests fail.
    """

    def test_core_telemetry_survives_missing_otlp_exporter(self):
        """Blocking opentelemetry.exporter.otlp must not disable telemetry."""
        import importlib
        import sys

        blocked = "opentelemetry.exporter.otlp"

        class _Blocker:
            def find_spec(self, name, path=None, target=None):
                if name.startswith(blocked):
                    raise ImportError("simulated: %s not installed" % name)
                return None

        saved_modules = {
            name: mod
            for name, mod in sys.modules.items()
            if name.startswith(blocked) or name.startswith("backend.telemetry")
        }
        blocker = _Blocker()
        sys.meta_path.insert(0, blocker)
        try:
            for name in list(sys.modules):
                if name.startswith(blocked) or name.startswith("backend.telemetry"):
                    del sys.modules[name]
            cfg = importlib.import_module("backend.telemetry.otel_config")

            # The whole point: core telemetry stays up ...
            assert cfg.TELEMETRY_AVAILABLE is True
            # ... and only OTLP is marked unavailable.
            assert cfg.OTLP_AVAILABLE is False
            # The Prometheus exporter and instrumentation must still be usable.
            assert cfg.PrometheusMetricReader is not None
            assert cfg.FastAPIInstrumentor is not None
            assert cfg.SQLAlchemyInstrumentor is not None
        finally:
            sys.meta_path.remove(blocker)
            for name in list(sys.modules):
                if name.startswith(blocked) or name.startswith("backend.telemetry"):
                    del sys.modules[name]
            sys.modules.update(saved_modules)
            importlib.import_module("backend.telemetry.otel_config")

    def test_otlp_available_when_exporter_present(self):
        """Sanity check the flag is not just hardcoded False.

        Conditional on the exporter ACTUALLY being installed, because it
        legitimately is not everywhere.  The OTLP exporter drags in grpcio,
        which has no wheel on several platforms we support -- requirements.txt
        already excludes it on Windows ARM64 for exactly this reason, and
        NetBSD hits the same wall (observed 2026-08-26: this assert was the only
        failure in an otherwise green 7273-test run).  Asserting True
        unconditionally tested the build environment, not the code: on a host
        without the exporter, `OTLP_AVAILABLE is False` is the CORRECT answer
        and the module's own try/except is what makes that safe.
        """
        import pytest

        try:
            import opentelemetry.exporter.otlp.proto.grpc.trace_exporter  # noqa: F401
        except ImportError as exc:
            pytest.skip(f"OTLP exporter not installed on this platform: {exc}")

        from backend.telemetry import otel_config

        assert otel_config.OTLP_AVAILABLE is True


class TestOtlpTransport:
    """28.4: the OTLP exporters never use unverified TLS.  https verifies;
    http is the operator's own plaintext choice; a bare host:port is
    plaintext only on loopback (the old ``insecure=True`` sent it in the
    clear to any host)."""

    def test_scheme_and_loopback_decide(self):
        from backend.telemetry.otel_config import otlp_plaintext

        assert otlp_plaintext("https://collector.example.com:4317") is False
        assert otlp_plaintext("http://collector.example.com:4317") is True
        assert otlp_plaintext("localhost:4317") is True
        assert otlp_plaintext("127.0.0.1:4317") is True
        assert otlp_plaintext("[::1]:4317") is True
        assert otlp_plaintext("collector.example.com:4317") is False
        assert otlp_plaintext("10.1.2.3:4317") is False

    @patch("backend.telemetry.otel_config.OTLP_AVAILABLE", True)
    @patch("backend.telemetry.otel_config.trace", MagicMock())
    @patch("backend.telemetry.otel_config.BatchSpanProcessor", MagicMock())
    @patch("backend.telemetry.otel_config.TracerProvider", MagicMock())
    def test_https_collector_gets_verified_tls(self):
        from backend.telemetry import otel_config

        exporter = MagicMock()
        with patch.object(otel_config, "OTLPSpanExporter", exporter, create=True):
            otel_config.setup_tracing(MagicMock(), "https://collector.example.com:4317")
        assert exporter.call_args.kwargs["insecure"] is False
