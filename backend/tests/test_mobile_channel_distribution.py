from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from domains.revenue.pricing_router import revenue_mobile


@pytest.mark.asyncio
async def test_channel_distribution_groups_legacy_and_structured_sources(monkeypatch):
    stay = {"check_in": "2026-11-10", "check_out": "2026-11-12", "commission_pct": 10}
    bookings = MagicMock()
    bookings.find.return_value.to_list = AsyncMock(
        return_value=[
            {**stay, "id": "one", "source": "hotelrunner"},
            {**stay, "id": "two", "source": {"provider": "hotelrunner"}},
            {**stay, "id": "three"},
        ]
    )
    charges = MagicMock()
    charges.find.return_value.to_list = AsyncMock(return_value=[{"total": 100}])
    monkeypatch.setattr(revenue_mobile, "db", SimpleNamespace(bookings=bookings, folio_charges=charges))
    monkeypatch.setattr(revenue_mobile, "get_current_user", AsyncMock(return_value=SimpleNamespace(tenant_id="demo")))

    report = await revenue_mobile.get_channel_distribution_mobile(start_date="2026-11-02", end_date="2026-12-02", credentials=None)

    channels = {row["channel"]: row for row in report["channels"]}
    assert channels.keys() == {"hotelrunner", "direct"}
    channel = channels["hotelrunner"]
    assert channel["bookings_count"] == 2
    assert channel["room_nights"] == 4
    assert channel["gross_revenue"] == 200
    assert channel["commission"] == 20
    assert channel["net_revenue"] == 180
    assert channels["direct"]["bookings_count"] == 1
    assert report["summary"]["total_net_revenue"] == 270


@pytest.mark.asyncio
async def test_imported_segment_preserves_mixed_dates_and_numeric_strings(monkeypatch):
    bookings, charges = MagicMock(), MagicMock()
    bookings.find.return_value.to_list = AsyncMock(return_value=[
        {"id": "one", "market_segment": {"name": "Corporate"}, "check_in": "2026-11-10T20:00:00+03:00",
         "check_out": "2026-11-12"},
        {"id": "two", "market_segment": ["unknown"], "check_in": "2026-11-10", "check_out": None},
    ])
    charges.find.return_value.to_list = AsyncMock(return_value=[{"total": "100.25"}])
    monkeypatch.setattr(revenue_mobile, "db", SimpleNamespace(bookings=bookings, folio_charges=charges))
    monkeypatch.setattr(revenue_mobile, "get_current_user", AsyncMock(return_value=SimpleNamespace(tenant_id="demo")))
    report = await revenue_mobile.get_segment_distribution_mobile("2026-11-02", "2026-12-02", None)
    rows = {row["segment"]: row for row in report["segments"]}
    assert rows["Corporate"]["room_nights"] == 2 and rows["Corporate"]["revenue"] == 100.25
    assert rows["other"]["room_nights"] == 0


@pytest.mark.asyncio
async def test_total_revenue_groups_imported_amounts_consistently(monkeypatch):
    ledger = MagicMock()
    ledger.find.return_value.to_list = AsyncMock(side_effect=[
        [{"date": "2026-11-15", "charge_category": "room", "total": "210.10"},
         {"date": "2026-11-15", "charge_category": "room", "total": "0.20"}],
        [],
    ])
    monkeypatch.setattr(revenue_mobile, "db", SimpleNamespace(folio_charges=ledger))
    monkeypatch.setattr(revenue_mobile, "get_current_user", AsyncMock(return_value=SimpleNamespace(tenant_id="demo")))
    report = await revenue_mobile.get_total_revenue_mobile("2026-11-02", "2026-12-02", None)
    assert float(report["total_revenue"]) == report["revenue_by_category"]["room"] == 210.30
    assert report["daily_breakdown"] == [{"date": "2026-11-15", "revenue": 210.30}]


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown", [None, "", "broken", -1, "NaN", "inf", 101, True])
async def test_missing_rate_keeps_gross_and_preserves_other_channels(monkeypatch, unknown):
    bookings = MagicMock()
    bookings.find.return_value.to_list = AsyncMock(return_value=[
        {"id": "explicit-zero", "source": "direct", "commission_pct": "0"},
        {"id": "known", "source": "agency", "commission_pct": "15"},
        {"id": "unverified", "source": "agency", "commission_pct": unknown},
    ])
    charges = MagicMock()
    charges.find.return_value.to_list = AsyncMock(return_value=[{"total": 100}])
    monkeypatch.setattr(revenue_mobile, "db", SimpleNamespace(bookings=bookings, folio_charges=charges))
    monkeypatch.setattr(revenue_mobile, "get_current_user", AsyncMock(return_value=SimpleNamespace(tenant_id="demo")))
    result = await revenue_mobile.get_channel_distribution_mobile("2026-11-01", "2026-11-30", None)
    channels = {row["channel"]: row for row in result["channels"]}
    assert channels["direct"]["commission"] == channels["direct"]["commission_pct"] == 0
    assert channels["direct"]["net_revenue"] == 100
    assert channels["agency"]["missing_rate_count"] == 1
    assert channels["agency"]["gross_revenue"] == 200
    for key in ("commission", "commission_pct", "net_revenue", "avg_booking_value"):
        assert channels["agency"][key] is None
    assert result["summary"]["total_gross_revenue"] == 300
    assert result["summary"]["missing_rate_count"] == 1
    assert result["top_channel"] is None
    for key in ("total_commission", "effective_commission_pct", "total_net_revenue"):
        assert result["summary"][key] is None
