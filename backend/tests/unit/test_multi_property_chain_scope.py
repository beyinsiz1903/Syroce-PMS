from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from domains.pms.enterprise_router import (
    _business_date_alignment,
    _chain_property_metrics,
    _chain_scope,
    _safe_decimal,
)
from modules.pms_core.chain_access import resolve_chain_properties


class _Cursor:
    def __init__(self, docs):
        self.docs = docs

    def sort(self, *_args):
        return self

    async def to_list(self, _limit):
        return self.docs


class _Tenants:
    def __init__(self, own, members):
        self.own = own
        self.members = members

    async def find_one(self, query, _projection):
        candidates = query.get("$or", [{"id": query.get("id")}])
        return self.own if any(value in {self.own.get("id"), self.own.get("tenant_id")} for item in candidates for value in item.values()) else None

    def find(self, query, _projection):
        assert query == {"chain_id": self.own["chain_id"], "subscription_status": {"$ne": "archived"}}
        return _Cursor(self.members)


@pytest.mark.asyncio
async def test_chain_scope_uses_explicit_chain_id(monkeypatch):
    own = {
        "id": "hotel-a",
        "property_name": "A",
        "chain_id": "chain-1",
        "is_chain_headquarters": True,
        "contact_email": "chain@example.com",
    }
    members = [own, {"id": "hotel-b", "property_name": "B", "chain_id": "chain-1"}]
    database = SimpleNamespace(tenants=_Tenants(own, members))
    monkeypatch.setattr("modules.pms_core.chain_access.get_system_db", lambda: database)

    resolved_own, resolved_members = await _chain_scope(
        SimpleNamespace(role="manager", tenant_id="hotel-a", email="chain@example.com")
    )

    assert resolved_own == own
    assert [member["id"] for member in resolved_members] == ["hotel-a", "hotel-b"]


@pytest.mark.asyncio
async def test_unchained_manager_sees_only_own_hotel(monkeypatch):
    own = {"id": "hotel-a", "property_name": "A", "chain_id": None}
    database = SimpleNamespace(tenants=_Tenants(own, []))
    monkeypatch.setattr("modules.pms_core.chain_access.get_system_db", lambda: database)

    _, members = await _chain_scope(SimpleNamespace(role="manager", tenant_id="hotel-a"))

    assert members == [own]


@pytest.mark.asyncio
async def test_chain_member_cannot_read_sibling_properties(monkeypatch):
    own = {"id": "hotel-b", "property_name": "B", "chain_id": "chain-1", "is_chain_headquarters": False}
    members = [
        {"id": "hotel-a", "property_name": "A", "chain_id": "chain-1", "is_chain_headquarters": True},
        own,
    ]
    database = SimpleNamespace(tenants=_Tenants(own, members))
    monkeypatch.setattr("modules.pms_core.chain_access.get_system_db", lambda: database)

    with pytest.raises(HTTPException) as exc:
        await resolve_chain_properties(SimpleNamespace(role="manager", tenant_id="hotel-b"), require_headquarters=True)

    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_headquarters_property_admin_is_not_implicitly_chain_admin(monkeypatch):
    own = {
        "id": "hotel-a",
        "property_name": "A",
        "chain_id": "chain-1",
        "is_chain_headquarters": True,
        "contact_email": "chain@example.com",
    }
    database = SimpleNamespace(tenants=_Tenants(own, [own]))
    monkeypatch.setattr("modules.pms_core.chain_access.get_system_db", lambda: database)

    with pytest.raises(HTTPException) as exc:
        await resolve_chain_properties(
            SimpleNamespace(role="admin", tenant_id="hotel-a", email="property-manager@example.com"),
            require_headquarters=True,
        )

    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_chain_scope_rejects_non_management_role():
    with pytest.raises(HTTPException) as exc:
        await _chain_scope(SimpleNamespace(role="housekeeping", tenant_id="hotel-a"))
    assert exc.value.status_code == 403


def test_safe_decimal_does_not_propagate_invalid_stored_values():
    assert _safe_decimal("12.50") == Decimal("12.50")
    assert _safe_decimal("not-a-number") == Decimal("0")


def test_chain_business_date_alignment_is_explicit():
    assert _business_date_alignment(
        [{"business_date": "2026-09-30"}, {"business_date": "2026-09-30"}]
    ) == (["2026-09-30"], True)
    assert _business_date_alignment(
        [{"business_date": "2026-09-29"}, {"business_date": "2026-09-30"}]
    ) == (["2026-09-29", "2026-09-30"], False)


class _MetricCollection:
    def __init__(self, docs=None, count=None, one=None):
        self.docs = docs or []
        self.count = count
        self.one = one
        self.last_find_query = None

    async def count_documents(self, query):
        return self.count(query) if callable(self.count) else int(self.count or 0)

    def find(self, _query, _projection):
        self.last_find_query = _query
        return _Cursor(self.docs)

    async def find_one(self, _query, _projection):
        return self.one


@pytest.mark.asyncio
async def test_chain_property_metrics_preserve_currency_and_operational_sources():
    def booking_count(query):
        if "created_at" in query:
            return 3
        if "check_in" in query:
            return 2
        if "check_out" in query:
            return 1
        return 0

    def room_count(query):
        return 1 if any("status" in clause and isinstance(clause["status"], dict) for clause in query.get("$or", [])) else 4

    database = SimpleNamespace(
        rooms=_MetricCollection(count=room_count),
        guests=_MetricCollection(count=50),
        bookings=_MetricCollection(count=booking_count),
        housekeeping_tasks=_MetricCollection(count=2),
        folios=_MetricCollection(docs=[{"balance": 125, "currency": "EUR"}]),
        payments=_MetricCollection(docs=[
            {"amount": 520, "currency": "EUR", "idempotency_key": "receipt", "status": "paid"},
            {"amount": 520, "currency": "EUR", "idempotency_key": "receipt", "status": "paid"},
            {"amount": 20, "currency": "EUR", "payment_type": "refund", "status": "refunded"},
            {"amount": 200, "currency": "EUR", "status": "pending"},
            {"amount": 50, "currency": "EUR", "method": "city_ledger"},
        ]),
        folio_charges=_MetricCollection(docs=[{"total": 300, "currency": "EUR"}]),
        hotel_settings=_MetricCollection(one={"currency": "EUR"}),
        provider_connections=_MetricCollection(one=None),
        tenant_settings=_MetricCollection(
            one={
                "business_date": "2026-09-29",
                "nilvera": {"enabled": True, "api_key_enc": "set"},
            }
        ),
    )

    result = await _chain_property_metrics(
        database,
        {"id": "hotel-a", "property_name": "A", "total_rooms": 10},
        "2026-09-30T00:00:00+00:00",
        "2026-10-01T00:00:00+00:00",
    )

    assert result["occupancy_pct"] == 40.0
    assert result["business_date"] == "2026-09-29"
    assert result["arrivals_today"] == 2
    assert result["departures_today"] == 1
    assert result["pickup_7d"] == 3
    assert result["housekeeping_pending"] == 2
    assert result["out_of_order_rooms"] == 1
    assert result["outstanding_by_currency"] == {"EUR": 125.0}
    assert result["today_revenue_by_currency"] == {"EUR": 500.0}
    assert result["room_revenue_by_currency"] == {"EUR": 300.0}
    assert result["adr_by_currency"] == {"EUR": 75.0}

    assert database.payments.last_find_query["$or"][0] == {
        "business_date": {"$gte": "2026-09-29", "$lt": "2026-09-30"},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("second_currency,second_day,expected", [
    ("EUR", "2026-10-18", None),
    ("TRY", "2026-10-17", None),
    ("TRY", "2026-10-18", 600.0),
])
async def test_chain_summary_only_has_single_collection_total_for_compatible_rows(monkeypatch, second_currency, second_day, expected):
    from domains.pms import enterprise_router

    async def properties(_user):
        return {"id": "head", "chain_id": "chain"}, [{"id": "head"}, {"id": "branch"}]

    async def metrics(_database, member, *_):
        result = dict.fromkeys(("total_rooms", "occupied_rooms", "total_guests", "arrivals_today", "departures_today",
            "pickup_7d", "housekeeping_pending", "out_of_order_rooms", "open_folios", "today_revenue", "occupancy_pct"), 0)
        if member["id"] == "head":
            return {**result, "business_date": "2026-10-18", "today_revenue_by_currency": {"TRY": 500}}
        return {**result, "business_date": second_day, "today_revenue_by_currency": {second_currency: 100}}

    monkeypatch.setattr(enterprise_router, "_chain_scope", properties)
    monkeypatch.setattr(enterprise_router, "_chain_property_metrics", metrics)
    monkeypatch.setattr("core.tenant_db.get_system_db", lambda: None)
    response = await enterprise_router.get_multi_property_dashboard(current_user=SimpleNamespace(tenant_id="head"))
    assert response["summary"]["total_revenue"] == expected
    breakdown = {"TRY": 600.0} if second_currency == "TRY" else {"TRY": 500.0, "EUR": 100.0}
    assert response["summary"]["total_revenue_by_currency"] == breakdown
