"""Acente (B2B) SPA rezervasyonu otelin gerçek SPA takvimine düşmeli.

Önceden ``POST /api/b2b/spa/booking`` kimsenin okumadığı ``spa_bookings``
koleksiyonuna "confirmed" yazıyordu: acente onay alıyor, otelde randevu yoktu.
Artık otel ekranıyla aynı çekirdek (``create_appointment_for_tenant``)
kullanılıyor: terapist/oda seçimi, vardiya ve çakışma denetimi aynı.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

import core.entitlement as entitlement
import core.tenant_db as tenant_db
import modules.pms_core.report_period as report_period
from domains.spa import router as spa
from routers.b2b_api import services as b2b

IST = ZoneInfo("Europe/Istanbul")
SERVICE = {"id": "massage", "name": "Masaj", "category": "massage", "duration_minutes": 60,
           "tax_rate": 0.2, "price": 1500, "currency": "TRY", "active": True}
THERAPIST = {"id": "t", "work_start": "10:00", "work_end": "18:00", "active": True}
BOOKING = {"id": "bk1", "agency_id": "ag1", "status": "confirmed", "guest_name": "Ayşe Yılmaz",
           "guest_id": "g1", "room_number": "204"}
AGENCY = {"tenant_id": "hotel", "agency_id": "ag1"}


class Rows:
    def __init__(self, rows):
        self.rows = rows

    async def __aiter__(self):
        for row in self.rows:
            yield row


def _setup(monkeypatch, *, booking=BOOKING, service=SERVICE, therapists=(THERAPIST,),
           existing=None, conflict=None):
    insert = AsyncMock()
    database = SimpleNamespace(
        client=None,
        spa_services=SimpleNamespace(find_one=AsyncMock(return_value=service)),
        spa_therapists=SimpleNamespace(
            find=Mock(side_effect=lambda *a, **k: Rows(list(therapists))),
            find_one=AsyncMock(side_effect=lambda q, **k: next((t for t in therapists if t["id"] == q["id"]), None)),
        ),
        spa_rooms=SimpleNamespace(find=Mock(side_effect=lambda *a, **k: Rows([{"id": "r"}]))),
        spa_appointments=SimpleNamespace(insert_one=insert, find_one=AsyncMock(return_value=existing)),
    )

    async def locked(**kwargs):
        return await kwargs["callback"](None)

    monkeypatch.setattr(entitlement, "check_module_access", AsyncMock(return_value=True))
    monkeypatch.setattr(b2b, "_agency_owns_booking", AsyncMock(return_value=booking))
    monkeypatch.setattr(tenant_db, "get_system_db", lambda: database)
    monkeypatch.setattr(report_period, "hotel_zone", AsyncMock(return_value=IST))
    monkeypatch.setattr(spa, "_ensure_indexes", AsyncMock())
    monkeypatch.setattr(spa, "get_system_db", lambda: database)
    monkeypatch.setattr(spa, "_check_conflict", AsyncMock(return_value=conflict))
    monkeypatch.setattr(spa, "with_resource_locks", locked)
    monkeypatch.setattr(spa, "hotel_zone", AsyncMock(return_value=IST))
    return database, insert


def _request(**overrides):
    payload = {"booking_id": "bk1", "service_id": "massage", "preferred_date": "2027-06-15",
               "preferred_time": "11:00", "notes": "Sırt ağrısı"}
    payload.update(overrides)
    return b2b.SpaBookingCreate(**payload)


async def test_agency_booking_creates_real_spa_appointment(monkeypatch):
    _, insert = _setup(monkeypatch)
    result = await b2b.b2b_spa_booking(_request(), AGENCY)

    insert.assert_awaited_once()
    stored = insert.await_args.args[0]
    assert stored["tenant_id"] == "hotel"
    assert stored["status"] == "scheduled"
    assert stored["therapist_id"] == "t" and stored["room_id"] == "r"
    # 11:00 İstanbul = 08:00 UTC
    assert stored["starts_at"] == "2027-06-15T08:00:00+00:00"
    assert stored["reservation_id"] == "bk1"
    assert stored["guest_name"] == "Ayşe Yılmaz"
    assert stored["agency_id"] == "ag1"
    assert stored["source"] == "b2b_api:ag1"
    assert stored["created_by"] == "b2b_api:ag1"
    assert stored["charge_to_room"] is False
    assert result["ok"] is True
    assert result["appointment"]["id"] == stored["id"]
    assert result["spa_booking"]["status"] == "confirmed"
    assert result["spa_booking"]["booking_id"] == "bk1"


async def test_agency_booking_outside_shift_is_refused_not_confirmed(monkeypatch):
    _, insert = _setup(monkeypatch)
    with pytest.raises(HTTPException) as caught:
        await b2b.b2b_spa_booking(_request(preferred_time="07:00"), AGENCY)
    assert caught.value.status_code == 409
    insert.assert_not_awaited()


async def test_agency_booking_conflict_is_refused(monkeypatch):
    _, insert = _setup(monkeypatch, conflict="Terapist bu saatte dolu")
    with pytest.raises(HTTPException) as caught:
        await b2b.b2b_spa_booking(_request(), AGENCY)
    assert caught.value.status_code == 409
    insert.assert_not_awaited()


async def test_repeated_request_returns_existing_appointment(monkeypatch):
    existing = {"id": "a1", "service_id": "massage", "starts_at": "2027-06-15T08:00:00+00:00",
                "ends_at": "2027-06-15T09:00:00+00:00", "status": "scheduled", "guest_name": "Ayşe Yılmaz"}
    _, insert = _setup(monkeypatch, existing=existing)
    result = await b2b.b2b_spa_booking(_request(), AGENCY)
    assert result["appointment"]["id"] == "a1"
    assert result["duplicate"] is True
    insert.assert_not_awaited()


@pytest.mark.parametrize("field,value", [("preferred_date", "15.06.2027"), ("preferred_time", "11"),
                                          ("preferred_time", ""), ("preferred_date", "")])
async def test_bad_date_or_time_is_422(monkeypatch, field, value):
    _, insert = _setup(monkeypatch)
    with pytest.raises(HTTPException) as caught:
        await b2b.b2b_spa_booking(_request(**{field: value}), AGENCY)
    assert caught.value.status_code == 422
    insert.assert_not_awaited()


async def test_group_size_other_than_one_is_422(monkeypatch):
    _, insert = _setup(monkeypatch)
    with pytest.raises(HTTPException) as caught:
        await b2b.b2b_spa_booking(_request(guest_count=2), AGENCY)
    assert caught.value.status_code == 422
    insert.assert_not_awaited()


async def test_cancelled_reservation_cannot_get_spa(monkeypatch):
    _, insert = _setup(monkeypatch, booking={**BOOKING, "status": "cancelled"})
    with pytest.raises(HTTPException) as caught:
        await b2b.b2b_spa_booking(_request(), AGENCY)
    assert caught.value.status_code == 409
    insert.assert_not_awaited()


async def test_unknown_or_inactive_service_is_404(monkeypatch):
    _, insert = _setup(monkeypatch, service={**SERVICE, "active": False})
    with pytest.raises(HTTPException) as caught:
        await b2b.b2b_spa_booking(_request(), AGENCY)
    assert caught.value.status_code == 404
    insert.assert_not_awaited()


async def test_other_agency_booking_is_404(monkeypatch):
    _, insert = _setup(monkeypatch, booking=None)
    with pytest.raises(HTTPException) as caught:
        await b2b.b2b_spa_booking(_request(), AGENCY)
    assert caught.value.status_code == 404
    insert.assert_not_awaited()


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_a, **_k):
        return self

    async def to_list(self, _n):
        return [dict(r) for r in self.rows]


async def test_service_list_shows_real_services_without_fake_fallback(monkeypatch):
    calls = []

    def find(query, projection):
        calls.append((query, projection))
        return _Cursor([])

    monkeypatch.setattr(entitlement, "check_module_access", AsyncMock(return_value=True))
    monkeypatch.setattr(b2b, "db", SimpleNamespace(spa_services=SimpleNamespace(find=find)), raising=False)
    result = await b2b.b2b_spa_services(AGENCY)
    assert result == {"services": []}
    query, projection = calls[0]
    # Otel SPA ekranı hizmetleri "active" alanıyla saklar.
    assert query == {"tenant_id": "hotel", "active": {"$ne": False}}
    # Komisyon gibi iç alanlar acenteye gösterilmez.
    assert "commission_rate" not in projection and projection.get("_id") == 0


async def test_service_list_keeps_legacy_duration_field(monkeypatch):
    row = {"id": "massage", "name": "Masaj", "category": "massage", "duration_minutes": 60, "price": 1500}
    monkeypatch.setattr(entitlement, "check_module_access", AsyncMock(return_value=True))
    monkeypatch.setattr(b2b, "db", SimpleNamespace(spa_services=SimpleNamespace(find=lambda q, p: _Cursor([row]))),
                        raising=False)
    result = await b2b.b2b_spa_services(AGENCY)
    assert result["services"][0]["duration"] == 60
    assert result["services"][0]["id"] == "massage"
