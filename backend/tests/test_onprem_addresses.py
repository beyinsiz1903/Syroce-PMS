"""A hotel's own install must not point guests, events or browsers at central.

Covers common.deployment, which decides the guest link address and the
trusted browser origins for central (default) and on-prem installs.
"""

import pytest

from common import deployment


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("SYROCE_DEPLOYMENT", "PUBLIC_APP_URL", "FRONTEND_URL", "CORS_ORIGINS"):
        monkeypatch.delenv(name, raising=False)


def test_central_keeps_its_historical_guest_links():
    assert deployment.is_onprem() is False
    assert deployment.online_checkin_url("bk-1") == "https://syroce.com/online-checkin/bk-1"
    assert deployment.login_url() == "https://syroce.com/login"


def test_onprem_guest_links_use_the_hotel_address(monkeypatch):
    monkeypatch.setenv("SYROCE_DEPLOYMENT", "onprem")
    monkeypatch.setenv("PUBLIC_APP_URL", "https://otel.example.com/")

    assert deployment.online_checkin_url("bk-1") == "https://otel.example.com/online-checkin/bk-1"
    assert deployment.login_url() == "https://otel.example.com/login"


def test_onprem_without_public_address_has_no_guest_links(monkeypatch):
    monkeypatch.setenv("SYROCE_DEPLOYMENT", "onprem")
    monkeypatch.setenv("PUBLIC_APP_URL", "")

    assert deployment.online_checkin_url("bk-1") is None
    assert deployment.login_url() is None


def test_onprem_flag_is_case_and_space_tolerant(monkeypatch):
    monkeypatch.setenv("SYROCE_DEPLOYMENT", " OnPrem ")
    assert deployment.is_onprem() is True


def test_booking_id_is_escaped_in_the_link(monkeypatch):
    monkeypatch.setenv("SYROCE_DEPLOYMENT", "onprem")
    monkeypatch.setenv("PUBLIC_APP_URL", "https://otel.example.com")

    url = deployment.online_checkin_url("a/../b?x=1")
    assert url == "https://otel.example.com/online-checkin/a%2F..%2Fb%3Fx%3D1"


def test_central_origins_are_trusted_only_on_central(monkeypatch):
    assert "https://pms.syroce.com" in deployment.central_web_origins()

    monkeypatch.setenv("SYROCE_DEPLOYMENT", "onprem")
    assert deployment.central_web_origins() == ()


def test_onprem_own_origins_include_lan_and_public_address(monkeypatch):
    monkeypatch.setenv("SYROCE_DEPLOYMENT", "onprem")
    monkeypatch.setenv("CORS_ORIGINS", "https://PMS.otel.local")
    monkeypatch.setenv("PUBLIC_APP_URL", "https://otel.example.com/app")

    assert deployment.onprem_own_origins() == ["https://pms.otel.local", "https://otel.example.com"]


def test_own_origins_are_empty_on_central(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://pms.otel.local")
    assert deployment.onprem_own_origins() == []
