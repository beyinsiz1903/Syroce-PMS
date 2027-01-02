"""The sign-up code used its own SMTP login while every other mail went through
Resend: on an install with only Resend no guest ever received a code."""
import logging
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import HTTPException

import core.email
from modules.messaging.email_service import EmailService

pytestmark = pytest.mark.asyncio


@pytest.fixture
def service(monkeypatch):
    for key in ("EMAIL_MODE", "MAIL_PROVIDER", "SMTP_USERNAME", "SMTP_PASSWORD", "RESEND_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(core.email, "DEFAULT_FROM", "Syroce <test@example.com>")
    return EmailService()


async def test_code_goes_through_resend_when_there_is_no_smtp_login(service, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "test-only")
    send = AsyncMock(return_value={"sent": True})
    monkeypatch.setattr(core.email, "send_email", send)
    assert await service.send_verification_code("guest@example.com", "123456", "Ada") is True
    assert send.await_args.args[0] == "guest@example.com" and "123456" in send.await_args.args[2]


async def test_an_smtp_login_still_wins(service, monkeypatch):
    monkeypatch.setenv("RESEND_API_KEY", "test-only")
    service.smtp_username, service.smtp_password = "isolated", "test-only"
    send, server = AsyncMock(), Mock()
    monkeypatch.setattr(core.email, "send_email", send)
    monkeypatch.setattr("modules.messaging.email_service.smtplib.SMTP", Mock(return_value=server))
    assert await service.send_verification_code("guest@example.com", "123456") is True
    server.sendmail.assert_called_once()
    send.assert_not_awaited()


async def test_unsent_code_is_a_failure_and_stays_out_of_the_log(service, caplog):
    with caplog.at_level(logging.DEBUG):
        assert await service.send_verification_code("guest@example.com", "123456") is False
        assert await service.send_password_reset_code("guest@example.com", "654321") is False
    assert "123456" not in caplog.text and "654321" not in caplog.text


async def test_sign_up_says_so_when_production_cannot_send(service, monkeypatch):
    from routers import auth

    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setattr("modules.messaging.email_service.email_service", service)
    data = auth.EmailVerificationRequest(email="guest@example.com", name="Ada", password="test-only-Pass1", user_type="guest")
    with pytest.raises(HTTPException) as caught:
        await auth.request_verification_code(data, Mock())
    assert caught.value.status_code == 503
