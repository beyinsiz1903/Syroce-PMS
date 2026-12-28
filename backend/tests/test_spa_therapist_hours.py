"""Spa appointments must fall inside the therapist's working hours."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from domains.spa import router as spa

IST = ZoneInfo("Europe/Istanbul")
SERVICE = {"name": "Masaj", "category": "massage", "duration_minutes": 60, "tax_rate": 20, "price": 1500}
THERAPIST = {"id": "t", "work_start": "10:00", "work_end": "18:00", "active": True}


class Rows:
    def __init__(self, rows):
        self.rows = rows

    async def __aiter__(self):
        for row in self.rows:
            yield row


def _setup(monkeypatch, therapists=(THERAPIST,)):
    insert = AsyncMock()
    database = SimpleNamespace(
        client=None,
        spa_services=SimpleNamespace(find_one=AsyncMock(return_value=SERVICE)),
        spa_therapists=SimpleNamespace(
            find=Mock(side_effect=lambda *a, **k: Rows(list(therapists))),
            find_one=AsyncMock(side_effect=lambda q, **k: next((t for t in therapists if t["id"] == q["id"]), None)),
        ),
        spa_rooms=SimpleNamespace(find=Mock(side_effect=lambda *a, **k: Rows([{"id": "r"}]))),
        spa_appointments=SimpleNamespace(insert_one=insert),
    )

    async def locked(**kwargs):
        return await kwargs["callback"](None)

    monkeypatch.setattr(spa, "require_spa_ops", lambda _: None)
    monkeypatch.setattr(spa, "_ensure_indexes", AsyncMock())
    monkeypatch.setattr(spa, "get_system_db", lambda: database)
    monkeypatch.setattr(spa, "_check_conflict", AsyncMock(return_value=None))
    monkeypatch.setattr(spa, "with_resource_locks", locked)
    monkeypatch.setattr(spa, "hotel_zone", AsyncMock(return_value=IST))
    return insert


USER = SimpleNamespace(tenant_id="hotel", username="operator", id="u")


@pytest.mark.parametrize("starts_at", ["2027-01-05T03:00:00Z", "2027-01-05T14:30:00Z", "2027-01-05T06:30:00Z"])
async def test_explicit_therapist_outside_hours_rejected(monkeypatch, starts_at):
    # 06:00, 17:30-18:30 and 09:30-10:30 local: each leaves the 10:00-18:00 shift.
    insert = _setup(monkeypatch)
    body = spa.AppointmentIn(service_id="massage", therapist_id="t", starts_at=starts_at, guest_name="Misafir")
    with pytest.raises(HTTPException, match="çalışmıyor") as caught:
        await spa.create_appointment(body, USER)
    assert caught.value.status_code == 409
    insert.assert_not_awaited()


async def test_explicit_therapist_inside_hours_accepted(monkeypatch):
    insert = _setup(monkeypatch)
    body = spa.AppointmentIn(service_id="massage", therapist_id="t", starts_at="2027-01-05T07:00:00Z", guest_name="Misafir")
    appt = await spa.create_appointment(body, USER)
    assert appt["therapist_id"] == "t"
    insert.assert_awaited_once()


async def test_auto_pick_skips_off_shift_therapist(monkeypatch):
    night = {"id": "night", "work_start": "22:00", "work_end": "06:00", "active": True}
    _setup(monkeypatch, therapists=(night, THERAPIST))
    body = spa.AppointmentIn(service_id="massage", starts_at="2027-01-05T08:00:00Z", guest_name="Misafir")
    assert (await spa.create_appointment(body, USER))["therapist_id"] == "t"
    early = spa.AppointmentIn(service_id="massage", starts_at="2027-01-05T02:00:00Z", guest_name="Misafir")
    assert (await spa.create_appointment(early, USER))["therapist_id"] == "night"


async def test_auto_pick_with_nobody_on_shift_refuses(monkeypatch):
    _setup(monkeypatch)
    body = spa.AppointmentIn(service_id="massage", starts_at="2027-01-05T03:00:00Z", guest_name="Misafir")
    with pytest.raises(HTTPException, match="Uygun terapist"):
        await spa.create_appointment(body, USER)


async def test_non_working_day_rejected(monkeypatch):
    weekdays_only = {**THERAPIST, "working_days": [1, 2, 3, 4, 5]}
    _setup(monkeypatch, therapists=(weekdays_only,))
    sunday = spa.AppointmentIn(service_id="massage", therapist_id="t", starts_at="2027-01-10T08:00:00Z", guest_name="Misafir")
    with pytest.raises(HTTPException, match="çalışmıyor"):
        await spa.create_appointment(sunday, USER)


def test_overnight_shift_covers_after_midnight():
    night = {"work_start": "22:00", "work_end": "06:00"}
    from datetime import datetime

    start = datetime(2027, 1, 5, 2, 0, tzinfo=IST)
    end = datetime(2027, 1, 5, 3, 0, tzinfo=IST)
    assert spa._on_shift(night, start, end, IST)
    assert not spa._on_shift(night, datetime(2027, 1, 5, 12, 0, tzinfo=IST), datetime(2027, 1, 5, 13, 0, tzinfo=IST), IST)
