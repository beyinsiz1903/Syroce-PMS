from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routers.wbe_public as wbe
from core.tenant_db import get_current_tenant_id, tenant_context


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, _length):
        return self.rows


class FakeCollection:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.inserted = []

    async def find_one(self, query, _projection=None):
        return next((row for row in self.rows if all(row.get(k) == v for k, v in query.items())), None)

    def find(self, query, _projection=None):
        assert query["tenant_id"] == get_current_tenant_id()
        rows = [row for row in self.rows if all(row.get(k) == v for k, v in query.items())]
        return FakeCursor(rows)

    async def count_documents(self, _query):
        return 0

    async def insert_one(self, document):
        assert document["tenant_id"] == get_current_tenant_id()
        self.inserted.append(document)

    async def delete_one(self, _query):
        return None


@pytest.fixture
def client(monkeypatch):
    fake_db = SimpleNamespace(
        tenants=FakeCollection([{"id": "test_hotel", "property_name": "Test Otel", "currency": "TRY", "subscription_status": "active", "modules": {"booking_engine": True}}]),
        rooms=FakeCollection([
            {"id": "room-101", "tenant_id": "test_hotel", "room_number": "101", "room_type": "Standart", "capacity": 2, "base_price": 1500, "status": "available"},
            {"id": "room-102", "tenant_id": "test_hotel", "room_number": "102", "room_type": "Standart", "capacity": 2, "base_price": 1600, "status": "available"},
        ]),
        bookings=FakeCollection(),
        guests=FakeCollection(),
        folios=FakeCollection(),
        audit_logs=FakeCollection(),
        revenue_settings=FakeCollection(),
        hotel_settings=FakeCollection(),
    )
    monkeypatch.setattr(wbe, "db", fake_db)
    monkeypatch.setattr(wbe, "first_sellable_day", AsyncMock(return_value=date(2026, 1, 1)))
    monkeypatch.setattr(wbe, "enforce", AsyncMock())
    monkeypatch.setattr(wbe, "create_booking_atomic", AsyncMock())
    monkeypatch.setattr(wbe, "release_booking_nights", AsyncMock())
    monkeypatch.setattr(wbe, "generate_folio_number", AsyncMock(return_value="F-2026-0001"))
    monkeypatch.setattr(wbe, "encrypt_guest_insert", lambda value: value)
    monkeypatch.setattr(wbe, "send_email", AsyncMock(return_value={"sent": True, "id": "receipt-1", "provider": "ses"}))
    app = FastAPI()
    app.include_router(wbe.router)
    return TestClient(app), fake_db


def test_wbe_availability_uses_real_hotel_rooms(client):
    http, _db = client
    check_in = date.today()
    check_out = check_in + timedelta(days=2)
    response = http.get(f"/api/wbe/test_hotel/availability?check_in={check_in}&check_out={check_out}&adults=2")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["room_type_id"] == "Standart"
    assert data[0]["available_count"] == 2
    assert data[0]["price_per_night"] == 1500
    assert data[0]["total_price"] == 3000
    assert data[0]["currency"] == "TRY"


def test_wbe_booking_creates_guest_booking_folio_and_audit(client):
    http, fake_db = client
    check_in = date.today()
    check_out = check_in + timedelta(days=2)
    payload = {"room_type_id": "Standart", "check_in": check_in.isoformat(), "check_out": check_out.isoformat(), "adults": 2, "children": 0, "guest_name": "Test User", "guest_email": "test@example.com", "guest_phone": "1234567890", "special_requests": "Late check-in"}
    response = http.post("/api/wbe/test_hotel/book", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "pending"
    assert data["total_price"] == 3000
    assert fake_db.guests.inserted
    assert fake_db.folios.inserted
    assert fake_db.audit_logs.inserted[0]["action"] == "wbe_booking_created"
    wbe.create_booking_atomic.assert_awaited_once()
    wbe.send_email.assert_awaited_once()
    args, kwargs = wbe.send_email.await_args
    assert args[0] == "test@example.com"
    booking = wbe.create_booking_atomic.await_args.kwargs["booking_doc"]
    for value in [booking["confirmation_code"], check_in.strftime("%d.%m.%Y"),
                  check_out.strftime("%d.%m.%Y"), "3.000,00 TRY"]:
        assert value in kwargs["text"] and value in args[2]
    assert data["receipt_submitted"]
    assert fake_db.audit_logs.inserted[0]["details"]["receipt"]["provider_message_id"] == "receipt-1"


def test_wbe_invalid_dates(client):
    http, _db = client
    check_in = date.today()
    response = http.get(f"/api/wbe/test_hotel/availability?check_in={check_in}&check_out={check_in - timedelta(days=2)}")
    assert response.status_code == 400


def test_wbe_unknown_tenant_is_not_public(client):
    http, _db = client
    check_in = date.today()
    response = http.get(f"/api/wbe/unknown/availability?check_in={check_in}&check_out={check_in + timedelta(days=1)}")
    assert response.status_code == 404


def test_public_scope_requires_published_hotel_and_restores_context(client):
    http, store = client
    params = {"check_in": "2027-01-10", "check_out": "2027-01-12"}
    with tenant_context("other_hotel"):
        assert http.get("/api/wbe/test_hotel/availability", params=params).status_code == 403
        assert get_current_tenant_id() == "other_hotel"
    store.tenants.rows[0]["modules"]["booking_engine"] = False
    assert http.get("/api/wbe/test_hotel/availability", params=params).status_code == 404
    assert not store.guests.inserted
    assert get_current_tenant_id() is None

@pytest.mark.parametrize("failure", [RuntimeError("mail unavailable"), {"sent": False}, {"sent": True, "id": None}])
def test_mail_failure_preserves_committed_stay(client, failure):
    http, store = client
    if isinstance(failure, Exception):
        wbe.send_email.side_effect = failure
    else:
        wbe.send_email.return_value = failure
    response = http.post("/api/wbe/test_hotel/book", json={
        "room_type_id": "Standart", "check_in": "2027-02-03", "check_out": "2027-02-05",
        "guest_name": "Demo Guest", "guest_email": "test@example.com", "guest_phone": "5550000000",
    })
    assert response.status_code == 200
    assert response.json()["receipt_submitted"] is False
    assert response.json()["confirmation_number"] and len(store.folios.inserted) == 1
    wbe.release_booking_nights.assert_not_called()


def test_no_receipt_when_folio_rolled_back(client):
    http, store = client
    store.folios.insert_one = AsyncMock(side_effect=RuntimeError("folio unavailable"))
    with pytest.raises(RuntimeError, match="folio unavailable"):
        http.post("/api/wbe/test_hotel/book", json={
            "room_type_id": "Standart", "check_in": "2027-02-03", "check_out": "2027-02-05",
            "guest_name": "Demo Guest", "guest_email": "test@example.com", "guest_phone": "5550000000",
        })
    wbe.send_email.assert_not_called()
    wbe.release_booking_nights.assert_awaited_once()


@pytest.mark.parametrize("check_in,check_out,reason", [
    ("2026-12-30", "2027-01-02", "geçmiş"),
    ("2027-01-01", "2027-06-01", "en fazla"),
])
def test_past_and_endless_stays_are_refused(client, monkeypatch, check_in, check_out, reason):
    http, store = client
    monkeypatch.setattr(wbe, "first_sellable_day", AsyncMock(return_value=date(2027, 1, 1)))
    assert http.get(f"/api/wbe/test_hotel/availability?check_in={check_in}&check_out={check_out}").status_code == 400
    response = http.post("/api/wbe/test_hotel/book", json={
        "room_type_id": "Standart", "check_in": check_in, "check_out": check_out,
        "guest_name": "Demo Guest", "guest_email": "test@example.com", "guest_phone": "5550000000",
    })
    assert response.status_code == 400 and reason in response.json()["detail"]
    assert not store.guests.inserted
