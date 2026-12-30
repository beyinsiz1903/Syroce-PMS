"""One rule for a business day's arrivals, departures and nights ahead."""
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from domains.ai.occupancy_outlook import occupancy_outlook
from modules.pms_core.stay_night_metrics import (
    booking_movement_days,
    calculate_stay_night_metrics,
    count_day_movements,
    load_day_movements,
)

DAY = date(2026, 12, 28)
ROOMS = [{"id": f"r{number}"} for number in range(1, 7)]


def stay(**extra):
    return {"room_id": "r1", "status": "checked_in", "check_in": "2026-12-28", "check_out": "2026-12-29", **extra}


def test_guest_who_arrived_and_left_on_the_open_day_counts_in_both():
    # The clock already shows 30 December while the 28th is still open.
    left = stay(status="checked_out", checked_in_business_date="2026-12-28", checked_in_at="2026-12-30T09:00:00Z",
                checked_out_business_date="2026-12-28", checked_out_at="2026-12-30T10:00:00Z")
    assert count_day_movements([left], DAY) == {"arrivals": 1, "departures": 1, "staying_arrivals": 0}
    assert count_day_movements([left], date(2026, 12, 29)) == {"arrivals": 0, "departures": 0, "staying_arrivals": 0}


def test_plan_stands_until_the_movement_happens():
    assert booking_movement_days(stay(status="confirmed", checked_in_business_date="2026-12-20")) == (date(2026, 12, 28), date(2026, 12, 29))
    assert booking_movement_days(stay(check_in="2026-12-27", checked_in_business_date="2026-12-28")) == (date(2026, 12, 28), date(2026, 12, 29))
    # An undone check-out must not keep the guest departed.
    assert booking_movement_days(stay(checked_out_business_date="2026-12-28"))[1] == date(2026, 12, 29)


def test_cancelled_and_no_show_reservations_do_not_move():
    rows = [stay(status="cancelled"), stay(status="no_show"), stay(status="confirmed"), stay()]
    assert count_day_movements(rows, DAY) == {"arrivals": 2, "departures": 0, "staying_arrivals": 1}


async def test_load_selects_recorded_business_days_of_one_tenant():
    bookings = MagicMock()
    bookings.find.return_value.to_list = AsyncMock(return_value=[stay()])
    result = await load_day_movements(SimpleNamespace(bookings=bookings), "tenant-a", DAY)
    query = bookings.find.call_args.args[0]
    assert query["tenant_id"] == "tenant-a"
    assert {"checked_in_business_date": "2026-12-28"} in query["$or"]
    assert {"checked_out_business_date": "2026-12-28"} in query["$or"]
    assert result["arrivals"] == 1


@pytest.mark.parametrize("bookings,today,tomorrow", [
    ([stay()], 16.67, 0.0),
    ([stay(), stay(room_id="r2", status="confirmed", check_in="2026-12-29", check_out="2026-12-31")], 16.67, 16.7),
    ([stay(status="checked_out", check_out="2026-12-31", checked_out_business_date="2026-12-28")], 0, 0.0),
    ([], 0, 0.0),
])
def test_outlook_never_shows_a_room_no_reservation_holds(bookings, today, tomorrow):
    metrics = calculate_stay_night_metrics(bookings, ROOMS, DAY, date(2027, 1, 26), on_the_books=True)
    outlook = occupancy_outlook(metrics, upcoming_bookings=0)
    assert outlook["business_date"] == "2026-12-28"
    assert outlook["current_occupancy"] == today
    assert outlook["prediction"]["tomorrow_prediction"] == tomorrow


def test_next_seven_days_start_after_the_open_business_day():
    metrics = calculate_stay_night_metrics([stay(check_out="2026-12-30")], ROOMS, DAY, date(2027, 1, 26), on_the_books=True)
    # One of the next seven nights holds one of six rooms.
    assert occupancy_outlook(metrics, 0)["prediction"]["next_week_prediction"] == 2.4


def test_planned_metrics_keep_the_reserved_nights_of_an_early_departure():
    rows = [stay(status="checked_out", check_out="2026-12-31", checked_out_business_date="2026-12-28")]
    assert calculate_stay_night_metrics(rows, ROOMS, DAY, DAY)[0]["occupied_rooms"] == 1


async def test_outlook_endpoint_uses_the_open_business_day(monkeypatch):
    from domains.ai import endpoints

    metrics = AsyncMock(return_value=[
        {"date": "2026-12-28", "occupied_rooms": 1, "total_rooms": 6, "occupancy_rate": 16.67},
        *[{"date": f"2027-01-0{day}", "occupied_rooms": 0, "total_rooms": 6, "occupancy_rate": 0} for day in range(1, 8)],
    ])
    bookings = SimpleNamespace(count_documents=AsyncMock(return_value=3))
    monkeypatch.setattr(endpoints, "db", SimpleNamespace(bookings=bookings))
    monkeypatch.setattr(endpoints, "ensure_business_date_initialized", AsyncMock(return_value={"business_date": "2026-12-28"}))
    monkeypatch.setattr(endpoints, "load_stay_night_metrics", metrics)
    result = await endpoints.predict_occupancy(days=8, current_user=SimpleNamespace(tenant_id="tenant-a"), _perm=None)
    assert metrics.await_args.args[1:3] == ("tenant-a", DAY)
    assert result["upcoming_bookings"] == 3
    assert result["prediction"]["tomorrow_prediction"] == 0
