# Copyright (c) 2024-2026 Bryan Everly
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0).
# See the LICENSE file in the project root for the full terms.

"""
Tests for backend/services/email_service.py module.
Tests email service functionality.
"""

import ssl
from unittest.mock import MagicMock, patch

import pytest


class TestEmailServiceInit:
    """Tests for EmailService initialization."""

    @patch("backend.services.email_service.config")
    def test_init_does_not_snapshot_config(self, mock_config):
        """Config is resolved lazily at send time, not snapshotted in __init__.

        Phase 13.1: snapshotting would freeze the server scope and ignore the
        active tenant -- so __init__ must not read config at all.
        """
        from backend.services.email_service import EmailService

        EmailService()

        # Construction touches no config accessors.
        mock_config.get_email_config.assert_not_called()
        mock_config.get_smtp_config.assert_not_called()


class TestEmailServiceIsEnabled:
    """Tests for is_enabled method."""

    @patch("backend.services.email_service.config")
    def test_is_enabled_returns_true(self, mock_config):
        """Test is_enabled returns True when email is enabled."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {}
        mock_config.get_smtp_config.return_value = {}
        mock_config.is_email_enabled.return_value = True

        service = EmailService()

        assert service.is_enabled() is True

    @patch("backend.services.email_service.config")
    def test_is_enabled_returns_false(self, mock_config):
        """Test is_enabled returns False when email is disabled."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {}
        mock_config.get_smtp_config.return_value = {}
        mock_config.is_email_enabled.return_value = False

        service = EmailService()

        assert service.is_enabled() is False


class TestEmailServiceSendEmail:
    """Tests for send_email method."""

    @patch("backend.services.email_service.config")
    def test_send_email_disabled(self, mock_config):
        """Test send_email returns False when email is disabled."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {}
        mock_config.get_smtp_config.return_value = {}
        mock_config.is_email_enabled.return_value = False

        service = EmailService()
        result = service.send_email(
            to_addresses=["test@example.com"], subject="Test", body="Test body"
        )

        assert result is False

    @patch("backend.services.email_service.config")
    def test_send_email_no_recipients(self, mock_config):
        """Test send_email returns False when no recipients provided."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {}
        mock_config.get_smtp_config.return_value = {}
        mock_config.is_email_enabled.return_value = True

        service = EmailService()
        result = service.send_email(to_addresses=[], subject="Test", body="Test body")

        assert result is False

    @patch("backend.services.email_service.smtplib")
    @patch("backend.services.email_service.config")
    def test_send_email_success_no_ssl(self, mock_config, mock_smtplib):
        """Test send_email success without SSL."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {
            "from_address": "sender@example.com",
            "from_name": "Test Sender",
        }
        mock_config.get_smtp_config.return_value = {
            "host": "smtp.example.com",
            "port": 587,
            "username": "user",
            "password": "pass",
            "use_tls": True,
            "use_ssl": False,
            "timeout": 30,
        }
        mock_config.is_email_enabled.return_value = True

        mock_server = MagicMock()
        mock_smtplib.SMTP.return_value = mock_server

        service = EmailService()
        result = service.send_email(
            to_addresses=["recipient@example.com"],
            subject="Test Subject",
            body="Test body",
        )

        assert result is True
        mock_smtplib.SMTP.assert_called_once_with("smtp.example.com", 587, timeout=30)
        mock_server.starttls.assert_called_once()
        _assert_verifying(mock_server.starttls.call_args.kwargs["context"])
        mock_server.login.assert_called_once_with("user", "pass")
        mock_server.send_message.assert_called_once()
        mock_server.quit.assert_called_once()

    @patch("backend.services.email_service.smtplib")
    @patch("backend.services.email_service.config")
    def test_send_email_success_with_ssl(self, mock_config, mock_smtplib):
        """Test send_email success with SSL."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {
            "from_address": "sender@example.com",
            "from_name": "Test Sender",
        }
        mock_config.get_smtp_config.return_value = {
            "host": "smtp.example.com",
            "port": 465,
            "username": "user",
            "password": "pass",
            "use_tls": False,
            "use_ssl": True,
            "timeout": 30,
        }
        mock_config.is_email_enabled.return_value = True

        mock_server = MagicMock()
        mock_smtplib.SMTP_SSL.return_value = mock_server

        service = EmailService()
        result = service.send_email(
            to_addresses=["recipient@example.com"],
            subject="Test Subject",
            body="Test body",
        )

        assert result is True
        args, kwargs = mock_smtplib.SMTP_SSL.call_args
        assert args == ("smtp.example.com", 465) and kwargs["timeout"] == 30
        _assert_verifying(kwargs["context"])
        mock_server.starttls.assert_not_called()

    @patch("backend.services.email_service.smtplib")
    @patch("backend.services.email_service.config")
    def test_send_email_with_html_body(self, mock_config, mock_smtplib):
        """Test send_email with HTML body."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {
            "from_address": "sender@example.com",
            "from_name": "Test Sender",
        }
        mock_config.get_smtp_config.return_value = {
            "host": "smtp.example.com",
            "port": 587,
            "username": "",
            "password": "",
            "use_tls": False,
            "use_ssl": False,
            "timeout": 30,
        }
        mock_config.is_email_enabled.return_value = True

        mock_server = MagicMock()
        mock_smtplib.SMTP.return_value = mock_server

        service = EmailService()
        result = service.send_email(
            to_addresses=["recipient@example.com"],
            subject="Test Subject",
            body="Plain text body",
            html_body="<html><body>HTML body</body></html>",
        )

        assert result is True

    @patch("backend.services.email_service.smtplib")
    @patch("backend.services.email_service.config")
    def test_send_email_with_subject_prefix(self, mock_config, mock_smtplib):
        """Test send_email adds subject prefix if configured."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {
            "from_address": "sender@example.com",
            "from_name": "Test Sender",
            "templates": {"subject_prefix": "[SysManage]"},
        }
        mock_config.get_smtp_config.return_value = {
            "host": "smtp.example.com",
            "port": 587,
            "username": "",
            "password": "",
            "use_tls": False,
            "use_ssl": False,
            "timeout": 30,
        }
        mock_config.is_email_enabled.return_value = True

        mock_server = MagicMock()
        mock_smtplib.SMTP.return_value = mock_server

        service = EmailService()
        service.send_email(
            to_addresses=["recipient@example.com"],
            subject="Test Subject",
            body="Test body",
        )

        # Verify subject was prefixed in the send_message call
        mock_server.send_message.assert_called_once()

    @patch("backend.services.email_service.smtplib")
    @patch("backend.services.email_service.config")
    def test_send_email_with_custom_from_address(self, mock_config, mock_smtplib):
        """Test send_email with custom from address."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {
            "from_address": "default@example.com",
            "from_name": "Default Sender",
        }
        mock_config.get_smtp_config.return_value = {
            "host": "smtp.example.com",
            "port": 587,
            "username": "",
            "password": "",
            "use_tls": False,
            "use_ssl": False,
            "timeout": 30,
        }
        mock_config.is_email_enabled.return_value = True

        mock_server = MagicMock()
        mock_smtplib.SMTP.return_value = mock_server

        service = EmailService()
        result = service.send_email(
            to_addresses=["recipient@example.com"],
            subject="Test Subject",
            body="Test body",
            from_address="custom@example.com",
            from_name="Custom Sender",
        )

        assert result is True

    @patch("backend.services.email_service.smtplib")
    @patch("backend.services.email_service.config")
    def test_send_email_exception_handling(self, mock_config, mock_smtplib):
        """Test send_email handles exceptions gracefully."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {
            "from_address": "sender@example.com",
            "from_name": "Test Sender",
        }
        mock_config.get_smtp_config.return_value = {
            "host": "smtp.example.com",
            "port": 587,
            "username": "user",
            "password": "pass",
            "use_tls": True,
            "use_ssl": False,
            "timeout": 30,
        }
        mock_config.is_email_enabled.return_value = True

        mock_smtplib.SMTP.side_effect = Exception("Connection failed")

        service = EmailService()
        result = service.send_email(
            to_addresses=["recipient@example.com"],
            subject="Test Subject",
            body="Test body",
        )

        assert result is False

    @patch("backend.services.email_service.smtplib")
    @patch("backend.services.email_service.config")
    def test_send_email_multiple_recipients(self, mock_config, mock_smtplib):
        """Test send_email with multiple recipients."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {
            "from_address": "sender@example.com",
            "from_name": "Test Sender",
        }
        mock_config.get_smtp_config.return_value = {
            "host": "smtp.example.com",
            "port": 587,
            "username": "",
            "password": "",
            "use_tls": False,
            "use_ssl": False,
            "timeout": 30,
        }
        mock_config.is_email_enabled.return_value = True

        mock_server = MagicMock()
        mock_smtplib.SMTP.return_value = mock_server

        service = EmailService()
        result = service.send_email(
            to_addresses=[
                "user1@example.com",
                "user2@example.com",
                "user3@example.com",
            ],
            subject="Test Subject",
            body="Test body",
        )

        assert result is True


def _assert_verifying(context):
    """TLS that checks the server's certificate and name."""
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


class TestStartTLS:
    """Plain SMTP is a setting, but never when the server offers TLS."""

    @staticmethod
    def _send(mock_config, mock_smtplib, offers_starttls):
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {
            "from_address": "sender@example.com",
            "from_name": "Test Sender",
        }
        mock_config.get_smtp_config.return_value = {
            "host": "smtp.example.com",
            "port": 25,
            "username": "user",
            "password": "pass",
            "use_tls": False,
            "use_ssl": False,
            "timeout": 30,
        }
        mock_config.is_email_enabled.return_value = True
        mock_server = MagicMock()
        mock_server.has_extn.return_value = offers_starttls
        mock_smtplib.SMTP.return_value = mock_server
        sent = EmailService().send_email(
            to_addresses=["recipient@example.com"], subject="S", body="B"
        )
        assert sent is True
        mock_server.has_extn.assert_called_once_with("starttls")
        return mock_server

    @patch("backend.services.email_service.smtplib")
    @patch("backend.services.email_service.config")
    def test_offered_starttls_is_used_even_when_not_set(
        self, mock_config, mock_smtplib
    ):
        server = self._send(mock_config, mock_smtplib, offers_starttls=True)
        server.starttls.assert_called_once()
        _assert_verifying(server.starttls.call_args.kwargs["context"])
        server.login.assert_called_once_with("user", "pass")

    @patch("backend.services.email_service.smtplib")
    @patch("backend.services.email_service.config")
    def test_a_relay_without_tls_still_works_in_plain(self, mock_config, mock_smtplib):
        server = self._send(mock_config, mock_smtplib, offers_starttls=False)
        server.starttls.assert_not_called()
        server.send_message.assert_called_once()

    @patch("backend.services.email_service.smtplib")
    def test_a_failed_handshake_closes_the_connection(self, mock_smtplib):
        from backend.services.email_service import _connect

        server = MagicMock()
        server.starttls.side_effect = OSError("certificate verify failed")
        mock_smtplib.SMTP.return_value = server
        with pytest.raises(OSError):
            _connect("smtp.example.com", 587, 30, use_ssl=False, use_tls=True)
        server.close.assert_called_once()


class TestEmailServiceSendTestEmail:
    """Tests for send_test_email method."""

    @patch("backend.services.email_service.config")
    def test_send_test_email_calls_send_email(self, mock_config):
        """Test send_test_email calls send_email with correct parameters."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {}
        mock_config.get_smtp_config.return_value = {}
        mock_config.is_email_enabled.return_value = False

        service = EmailService()
        result = service.send_test_email("test@example.com")

        # Should return False since email is disabled
        assert result is False

    @patch("backend.services.email_service.smtplib")
    @patch("backend.services.email_service.config")
    def test_send_test_email_success(self, mock_config, mock_smtplib):
        """Test send_test_email sends test email successfully."""
        from backend.services.email_service import EmailService

        mock_config.get_email_config.return_value = {
            "from_address": "sender@example.com",
            "from_name": "Test Sender",
        }
        mock_config.get_smtp_config.return_value = {
            "host": "smtp.example.com",
            "port": 587,
            "username": "",
            "password": "",
            "use_tls": False,
            "use_ssl": False,
            "timeout": 30,
        }
        mock_config.is_email_enabled.return_value = True

        mock_server = MagicMock()
        mock_smtplib.SMTP.return_value = mock_server

        service = EmailService()
        result = service.send_test_email("test@example.com")

        assert result is True
        mock_server.send_message.assert_called_once()


class TestGlobalEmailServiceInstance:
    """Tests for global email_service instance."""

    def test_global_instance_exists(self):
        """Test that global email_service instance exists."""
        from backend.services.email_service import email_service

        assert email_service is not None

    def test_global_instance_type(self):
        """Test that global instance is correct type."""
        from backend.services.email_service import EmailService, email_service

        assert isinstance(email_service, EmailService)
