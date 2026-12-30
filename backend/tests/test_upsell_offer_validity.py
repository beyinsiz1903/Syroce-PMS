"""Fresh upsell offers must be acceptable on the hotel's open business day."""
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from core.business_date_service import load_hotel_clock
from domains.guest.experience_router import upsell

NOW = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)


def _settings(**fields):
    return SimpleNamespace(tenant_settings=SimpleNamespace(find_one=AsyncMock(return_value=fields or None)))


async def test_clock_holds_at_end_of_open_day_while_night_audit_is_behind():
    clock = await load_hotel_clock(_settings(business_date="2026-12-28"), "t", now=NOW)
    assert clock.business_date == date(2026, 12, 28)
    assert clock.now.isoformat() == "2026-12-28T23:59:59+03:00"


async def test_clock_is_the_wall_clock_when_the_day_is_current_missing_or_ahead():
    for fields in ({"business_date": "2026-12-30"}, {}, {"business_date": "2027-05-01"}):
        clock = await load_hotel_clock(_settings(**fields), "t", now=NOW)
        assert clock.now == NOW
        assert clock.business_date == date(2026, 12, 30)


async def test_bare_deadline_date_covers_the_whole_hotel_day():
    clock = await load_hotel_clock(_settings(business_date="2026-12-30"), "t", now=NOW)
    assert clock.deadline("2026-12-30") > clock.now
    assert clock.deadline("2026-12-29") < clock.now
    with pytest.raises(ValueError):
        clock.deadline("invalid")


def _hotel(monkeypatch, *, check_in, check_out, business_date):
    rooms = [
        {"id": "r1", "room_type": "Standard", "base_price": 100},
        {"id": "r2", "room_type": "Deluxe", "base_price": 150},
    ]
    booking = {"id": "b", "guest_id": None, "room_id": "r1", "check_in": check_in, "check_out": check_out}
    inserted = AsyncMock()
    monkeypatch.setattr(
        upsell,
        "db",
        SimpleNamespace(
            bookings=SimpleNamespace(find_one=AsyncMock(return_value=booking), count_documents=AsyncMock(return_value=0)),
            rooms=SimpleNamespace(find_one=AsyncMock(return_value=rooms[0]), find=lambda *_a, **_k: SimpleNamespace(to_list=AsyncMock(return_value=rooms))),
            tenant_settings=SimpleNamespace(find_one=AsyncMock(return_value={"business_date": business_date})),
            upsell_settings=SimpleNamespace(find_one=AsyncMock(return_value=None)),
            upsell_offers=SimpleNamespace(insert_many=inserted),
        ),
    )
    monkeypatch.setattr(upsell, "get_tenant_currency", AsyncMock(return_value=("TRY", "₺")))
    return inserted


async def _generate():
    return await upsell.generate_upsell_offers(booking_id="b", current_user=SimpleNamespace(tenant_id="t"), _perm=None)


@pytest.mark.parametrize("audit_lag", [0, 2])
@pytest.mark.parametrize("arrival_offset", [-1, 0, 1, 5])
async def test_no_generated_offer_is_born_expired(monkeypatch, audit_lag, arrival_offset):
    open_day = datetime.now(UTC).date() - timedelta(days=audit_lag)
    arrival = open_day + timedelta(days=arrival_offset)
    _hotel(monkeypatch, check_in=f"{arrival}T14:00:00", check_out=f"{arrival + timedelta(days=1)}T11:00:00", business_date=str(open_day))
    offers = (await _generate())["offers"]
    clock = await load_hotel_clock(upsell.db, "t")
    assert offers and not any(upsell._offer_expired(offer, clock) for offer in offers)
    assert ("early_checkin" in {offer["type"] for offer in offers}) == (arrival_offset > 0)


async def test_departed_stay_gets_no_new_offer(monkeypatch):
    today = datetime.now(UTC).date()
    inserted = _hotel(monkeypatch, check_in=str(today - timedelta(days=4)), check_out=str(today - timedelta(days=2)), business_date=str(today))
    with pytest.raises(HTTPException) as error:
        await _generate()
    assert error.value.status_code == 409
    inserted.assert_not_awaited()
