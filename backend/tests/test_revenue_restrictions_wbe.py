"""Tarih kısıtları (satış durdurma, girişe/çıkışa kapalı, en az gece) ve web fiyatı."""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import modules.pms_core.revenue_booking_quote as quote_module
from modules.pms_core.revenue_booking_quote import restriction_violations
from modules.pms_core.revenue_control_settings import DEFAULTS, snapshot, validate_patch
from routers import wbe_public as wbe
from tests.test_wbe_public import FakeCollection


def row(**overrides):
    base = {"date_from": "2027-01-10", "date_to": "2027-01-12", "stop_sell": False,
            "closed_to_arrival": False, "closed_to_departure": False, "min_stay": None}
    base.update(overrides)
    return base


def test_restrictions_is_a_versioned_section():
    assert DEFAULTS["restrictions"] == {}
    assert "restrictions" in snapshot(None)["section_revisions"]
    body = {"restrictions": {"Standart": [row(stop_sell=True)]},
            "expected_revisions": {"restrictions": snapshot(None)["section_revisions"]["restrictions"]}}
    assert validate_patch(body, {"Standart"})[0]["restrictions"]["Standart"][0]["stop_sell"] is True


@pytest.mark.parametrize("bad", [
    {"Bilinmeyen": [row(stop_sell=True)]},
    {"Standart": [row(date_from="2027-01-12", date_to="2027-01-10", stop_sell=True)]},
    {"Standart": [row(date_from="10.01.2027", stop_sell=True)]},
    {"Standart": [row()]},
    {"Standart": [row(min_stay=0)]},
    {"Standart": [row(stop_sell="evet")]},
    {"Standart": [{**row(stop_sell=True), "extra": 1}]},
])
def test_invalid_restrictions_are_rejected(bad):
    body = {"restrictions": bad, "expected_revisions": {"restrictions": snapshot(None)["section_revisions"]["restrictions"]}}
    with pytest.raises(HTTPException):
        validate_patch(body, {"Standart"})


def test_restriction_rules():
    stop = [row(stop_sell=True)]
    assert restriction_violations(stop, date(2027, 1, 8), date(2027, 1, 10))[0] == []  # çıkış günü gece sayılmaz
    assert restriction_violations(stop, date(2027, 1, 8), date(2027, 1, 11))[0]
    cta = [row(closed_to_arrival=True)]
    assert restriction_violations(cta, date(2027, 1, 11), date(2027, 1, 13))[0]
    assert restriction_violations(cta, date(2027, 1, 9), date(2027, 1, 13))[0] == []
    ctd = [row(closed_to_departure=True)]
    assert restriction_violations(ctd, date(2027, 1, 8), date(2027, 1, 12))[0]
    assert restriction_violations(ctd, date(2027, 1, 8), date(2027, 1, 13))[0] == []
    assert restriction_violations([row(min_stay=3), row(min_stay=2)], date(2027, 1, 10), date(2027, 1, 11)) == ([], 3)
    assert restriction_violations([row(min_stay=3)], date(2027, 1, 9), date(2027, 1, 11)) == ([], None)


@pytest.fixture
def wbe_client(monkeypatch):
    fake_db = SimpleNamespace(
        tenants=FakeCollection([{"id": "test_hotel", "property_name": "Test Otel", "currency": "TRY", "subscription_status": "active", "modules": {"booking_engine": True}}]),
        rooms=FakeCollection([
            {"id": "room-101", "tenant_id": "test_hotel", "room_number": "101", "room_type": "Standart", "capacity": 2, "base_price": 1500, "status": "available"},
            {"id": "room-201", "tenant_id": "test_hotel", "room_number": "201", "room_type": "Suit", "capacity": 2, "base_price": 3000, "status": "available"},
        ]),
        bookings=FakeCollection(), guests=FakeCollection(), folios=FakeCollection(), audit_logs=FakeCollection(),
        revenue_settings=FakeCollection(), hotel_settings=FakeCollection([{"tenant_id": "test_hotel", "currency": "TRY"}]),
    )
    monkeypatch.setattr(wbe, "db", fake_db)
    monkeypatch.setattr(wbe, "first_sellable_day", AsyncMock(return_value=date(2026, 1, 1)))
    monkeypatch.setattr(wbe, "enforce", AsyncMock())
    monkeypatch.setattr(wbe, "create_booking_atomic", AsyncMock())
    monkeypatch.setattr(wbe, "release_booking_nights", AsyncMock())
    monkeypatch.setattr(wbe, "generate_folio_number", AsyncMock(return_value="F-1"))
    monkeypatch.setattr(wbe, "encrypt_guest_insert", lambda value: value)
    monkeypatch.setattr(wbe, "send_email", AsyncMock(return_value={"sent": True, "id": "r", "provider": "ses"}))
    app = FastAPI()
    app.include_router(wbe.router)
    return TestClient(app), fake_db


GUEST = {"adults": 2, "children": 0, "guest_name": "Deneme Misafir", "guest_email": "misafir@example.invalid", "guest_phone": "+900000000"}


def test_stop_sell_hides_type_and_blocks_booking(wbe_client):
    http, db = wbe_client
    db.revenue_settings.rows.append({"tenant_id": "test_hotel", "restrictions": {"Standart": [row(stop_sell=True)]}})
    found = http.get("/api/wbe/test_hotel/availability", params={"check_in": "2027-01-11", "check_out": "2027-01-13"}).json()
    assert [item["room_type_id"] for item in found] == ["Suit"]
    response = http.post("/api/wbe/test_hotel/book", json={"room_type_id": "Standart", "check_in": "2027-01-11", "check_out": "2027-01-13", **GUEST})
    assert response.status_code == 404
    assert db.guests.inserted == []


def test_min_stay_applies_to_base_price_rooms(wbe_client):
    http, db = wbe_client
    db.revenue_settings.rows.append({"tenant_id": "test_hotel", "restrictions": {"Standart": [row(min_stay=3)]}})
    short = http.get("/api/wbe/test_hotel/availability", params={"check_in": "2027-01-10", "check_out": "2027-01-12"}).json()
    assert "Standart" not in [item["room_type_id"] for item in short]
    long = http.get("/api/wbe/test_hotel/availability", params={"check_in": "2027-01-10", "check_out": "2027-01-13"}).json()
    standart = next(item for item in long if item["room_type_id"] == "Standart")
    assert standart["total_price"] == 4500


def test_revenue_plan_price_is_used_for_web_and_stored_on_booking(wbe_client, monkeypatch):
    http, db = wbe_client
    db.revenue_settings.rows.append({"tenant_id": "test_hotel", "day_pricing": {"Standart": {"mon": {"rate": 2000, "min_stay": 1}}}})
    calls = []

    async def fake_quote(database, tenant_id, room_id, arrival, departure, currency):
        calls.append((room_id, arrival, departure, currency))
        return {"total_amount": 4100.0, "daily_rates": [{"date": "2027-01-11", "amount": 2000.0}, {"date": "2027-01-12", "amount": 2100.0}]}

    monkeypatch.setattr(quote_module, "quote", fake_quote)
    found = http.get("/api/wbe/test_hotel/availability", params={"check_in": "2027-01-11", "check_out": "2027-01-13"}).json()
    standart = next(item for item in found if item["room_type_id"] == "Standart")
    assert standart["total_price"] == 4100.0 and standart["price_per_night"] == 2050.0
    suit = next(item for item in found if item["room_type_id"] == "Suit")
    assert suit["total_price"] == 6000.0  # planı olmayan tip taban fiyatla kalır
    response = http.post("/api/wbe/test_hotel/book", json={"room_type_id": "Standart", "check_in": "2027-01-11", "check_out": "2027-01-13", **GUEST})
    assert response.status_code == 200, response.text
    assert response.json()["total_price"] == 4100.0
    booking = wbe.create_booking_atomic.await_args.kwargs["booking_doc"]
    assert booking["rate_source"] == "revenue_plan" and len(booking["daily_rates"]) == 2
    assert calls[0] == ("room-101", "2027-01-11", "2027-01-13", "TRY")


def test_plan_refusal_hides_type(wbe_client, monkeypatch):
    http, db = wbe_client
    db.revenue_settings.rows.append({"tenant_id": "test_hotel", "day_pricing": {"Standart": {}}})

    async def refuse(*_args):
        raise HTTPException(409, "Tarih kısıtı")

    monkeypatch.setattr(quote_module, "quote", refuse)
    found = http.get("/api/wbe/test_hotel/availability", params={"check_in": "2027-01-11", "check_out": "2027-01-13"}).json()
    assert [item["room_type_id"] for item in found] == ["Suit"]
