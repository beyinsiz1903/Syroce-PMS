"""Dinamik Fiyatlandırma ve Talep Tahmini aynı güne aynı fiyatı önermeli."""

from datetime import date, timedelta

import pytest

from domains.ai import dynamic_pricing_engine as dynamic_module
from domains.ai.dynamic_pricing_engine import DynamicPricingEngine
from domains.ai.predictive_engine import PredictiveEngine
from domains.ai.pricing_rules import expected_occupancy, price_factors
from tests.test_ai_domain import FakeDB

TODAY = date(2026, 12, 30)  # Çarşamba


def _stay(check_in, check_out, count=1):
    return [{"tenant_id": "t1", "status": "confirmed", "check_in": check_in, "check_out": check_out} for _ in range(count)]


def _hotel(bookings=()):
    return FakeDB(
        rooms=[{"tenant_id": "t1", "room_type": "Standart", "base_price": 1000} for _ in range(6)]
        + [{"tenant_id": "t1", "room_type": "Süit", "base_price": 3000} for _ in range(4)]
        # Sanal tutucu oda doluluğu ve ortalamayı değiştirmemeli.
        + [{"tenant_id": "t1", "room_type": "Standart", "base_price": 9999, "is_virtual": True}],
        bookings=list(bookings),
        competitor_rates=[
            {"tenant_id": "t1", "date": "2027-01-04", "room_type": "Süit", "competitor_name": "A", "rate": 1500},
            {"tenant_id": "t1", "date": "2027-01-04", "room_type": "Süit", "competitor_name": "B", "rate": 1700},
        ],
    )


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch):
    monkeypatch.setattr(dynamic_module, "hotel_today", lambda: TODAY)


@pytest.mark.asyncio
@pytest.mark.parametrize("room_type", [None, "Standart", "Süit", "Tanımsız"])
async def test_both_screens_recommend_the_same_price_every_day(room_type):
    db = _hotel(_stay("2026-12-31", "2027-01-08", 8) + _stay("2027-01-02T14:00:00", "2027-01-20T11:00:00"))
    forecast = await PredictiveEngine(db).predict_demand("t1", 30, room_type=room_type, today=TODAY)
    engine = DynamicPricingEngine(db)
    for day in forecast:
        single = await engine.recommend_price("t1", room_type, day["date"])
        assert single["recommended_price"] == day["recommended_price"], day["date"]
        assert single["demand_level"] == day["demand_level"]
        assert single["demand_factors"]["occupancy_forecast"] == day["occupancy_forecast"]


@pytest.mark.asyncio
async def test_empty_hotel_is_never_told_to_raise_a_weekday_price_for_a_near_date():
    result = await DynamicPricingEngine(_hotel()).recommend_price("t1", "Standart", TODAY.isoformat())
    assert result["demand_factors"]["urgency_factor"] == 1.0
    assert result["recommended_price"] == 900
    assert result["price_change_pct"] == -10


def test_near_date_increase_applies_only_when_rooms_are_filling():
    assert price_factors(60, TODAY, TODAY)["urgency_factor"] == 1.3
    assert price_factors(60, TODAY + timedelta(days=5), TODAY)["urgency_factor"] == 1.1
    assert price_factors(60, TODAY + timedelta(days=8), TODAY)["urgency_factor"] == 1.0
    assert price_factors(50, TODAY, TODAY)["urgency_factor"] == 1.0


@pytest.mark.asyncio
async def test_timed_stays_count_on_arrival_night_and_not_on_departure_day():
    db = _hotel(_stay("2026-12-31T14:00:00", "2027-01-02T11:00:00"))
    forecast = await PredictiveEngine(db).predict_demand("t1", 5, today=TODAY)
    assert [day["occupancy_forecast"] > 0 for day in forecast] == [False, True, True, False, False]


@pytest.mark.asyncio
async def test_forecast_dates_and_weekday_names_line_up():
    forecast = await PredictiveEngine(_hotel()).predict_demand("t1", 7, today=TODAY)
    assert [(day["date"], day["day_of_week"]) for day in forecast] == [
        ("2026-12-30", "Çarşamba"),
        ("2026-12-31", "Perşembe"),
        ("2027-01-01", "Cuma"),
        ("2027-01-02", "Cumartesi"),
        ("2027-01-03", "Pazar"),
        ("2027-01-04", "Pazartesi"),
        ("2027-01-05", "Salı"),
    ]


def test_expected_occupancy_never_invents_demand():
    assert expected_occupancy(0, 10, 25) == 0
    assert expected_occupancy(3, 0, 0) == 0
    assert expected_occupancy(9, 10, 40) == 100
