"""Backend tests for the SPA & Restaurant Dining Cross-Departmental Package Scheduler.

Locks in regressions for:
1. Retrieval of packages.
2. Cross-departmental conflict checking (overlapping spa times, overlapping dining times).
3. Atomic package booking creation (creation of linked spa, dining, and cross-booking records).
4. Idempotent room folio charge integration.
"""
from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import spa_dining_packages as spa_dining_router
from routers.spa_dining_packages import router as spa_dining_api_router

TENANT_ID = "t-pkg-1"
_THERAPIST_ID = "therapist-1"
_ROOM_ID = "room-1"
_OUTLET_ID = "outlet-1"
_TABLE_NUMBER = "T5"
_RESERVATION_ID = "res-hotel-123"


class _FakeCursor:
    def __init__(self, docs): self._docs = list(docs)
    def sort(self, *_a, **_kw): return self
    def __aiter__(self):
        self._it = iter(self._docs); return self
    async def __anext__(self):
        try: return next(self._it)
        except StopIteration: raise StopAsyncIteration
    async def to_list(self, *args, **kwargs): return list(self._docs)


class _MockCollection:
    def __init__(self, name, initial_docs=None):
        self.name = name
        self.docs = {d["id"]: dict(d) for d in (initial_docs or [])}

    async def find_one(self, flt, _proj=None, session=None, sort=None):
        for d in self.docs.values():
            if d.get("tenant_id") == flt.get("tenant_id"):
                match = True
                for k, v in flt.items():
                    if isinstance(v, dict) and "$in" in v:
                        match = match and d.get(k) in v["$in"]
                    elif isinstance(v, dict) and "$lte" in v:
                        match = match and d.get(k, "") <= v["$lte"]
                    elif isinstance(v, dict) and "$gte" in v:
                        match = match and d.get(k, "") >= v["$gte"] and d.get(k, "") < v.get("$lt", "9999")
                    elif k != "tenant_id" and d.get(k) != v:
                        match = False
                if match:
                    return dict(d)
        return None

    def find(self, flt, *_a, **_kw):
        matching = []
        for d in self.docs.values():
            if d.get("tenant_id") == flt.get("tenant_id"):
                match = True
                for k, v in flt.items():
                    if isinstance(v, dict) and "$in" in v:
                        match = match and d.get(k) in v["$in"]
                    elif isinstance(v, dict) and "$gte" in v:
                        match = match and d.get(k, "") >= v["$gte"] and d.get(k, "") < v.get("$lt", "9999")
                    elif k != "tenant_id" and d.get(k) != v:
                        match = False
                if match:
                    matching.append(dict(d))
        return _FakeCursor(matching)

    async def insert_one(self, doc, session=None):
        self.docs[doc["id"]] = dict(doc)
        return SimpleNamespace(inserted_id=doc["id"])

    async def update_one(self, flt, update, upsert=False, session=None):
        target = None
        for d in self.docs.values():
            if d.get("tenant_id") == flt.get("tenant_id"):
                match = True
                for k, v in flt.items():
                    if isinstance(v, dict) and "$in" in v:
                        match = match and d.get(k) in v["$in"]
                    elif isinstance(v, dict) and "$gte" in v:
                        match = match and d.get(k, "") >= v["$gte"] and d.get(k, "") < v.get("$lt", "9999")
                    elif k != "tenant_id" and d.get(k) != v:
                        match = False
                if match:
                    target = d
        if not target and upsert:
            target = {"id": str(len(self.docs)), "tenant_id": flt.get("tenant_id")}
            for k, v in flt.items():
                target[k] = v
            self.docs[target["id"]] = target

        if target:
            if "$set" in update:
                target.update(update["$set"])
            return SimpleNamespace(matched_count=1, modified_count=1)
        return SimpleNamespace(matched_count=0, modified_count=0)

    async def delete_one(self, flt):
        to_delete = None
        for d in self.docs.values():
            if d.get("tenant_id") == flt.get("tenant_id"):
                match = True
                for k, v in flt.items():
                    if isinstance(v, dict) and "$in" in v:
                        match = match and d.get(k) in v["$in"]
                    elif isinstance(v, dict) and "$gte" in v:
                        match = match and d.get(k, "") >= v["$gte"] and d.get(k, "") < v.get("$lt", "9999")
                    elif k != "tenant_id" and d.get(k) != v:
                        match = False
                if match:
                    to_delete = d["id"]
        if to_delete:
            del self.docs[to_delete]
            return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    async def create_index(self, keys, **kwargs):
        return "mock_index"


class _FakeDB:
    client = None
    def __init__(self):
        self.spa_locks = _MockCollection("spa_locks")
        self.tenant_settings = _MockCollection("tenant_settings", [{"id": "settings", "tenant_id": TENANT_ID, "business_date": "2026-06-28"}])
        self.spa_package_tariffs = _MockCollection("spa_package_tariffs")
        self.hotel_settings = _MockCollection("hotel_settings")
        self.pos_outlets = _MockCollection("pos_outlets", [{"id": _OUTLET_ID, "tenant_id": TENANT_ID, "outlet_name": "Teras"}])
        self.pos_table_reservations = _MockCollection("pos_table_reservations")
        self.spa_therapists = _MockCollection("spa_therapists", [{"id": _THERAPIST_ID, "tenant_id": TENANT_ID}])
        self.spa_rooms = _MockCollection("spa_rooms", [{"id": _ROOM_ID, "tenant_id": TENANT_ID}])
        self.spa_appointments = _MockCollection("spa_appointments")
        self.table_reservations = _MockCollection("table_reservations")
        self.table_layouts = _MockCollection("table_layouts", [{
            "id": "tbl-5",
            "tenant_id": TENANT_ID,
            "outlet_id": _OUTLET_ID,
            "table_number": _TABLE_NUMBER,
            "status": "available"
        }])
        self.bookings = _MockCollection("bookings", [{
            "id": _RESERVATION_ID,
            "tenant_id": TENANT_ID,
            "status": "in_house"
        }])
        self.spa_dining_package_bookings = _MockCollection("spa_dining_package_bookings")
        self.folio_postings = _MockCollection("folio_postings")


@pytest.fixture
def env(monkeypatch):
    fake_db = _FakeDB()
    monkeypatch.setattr(spa_dining_router, "get_system_db", lambda: fake_db)
    async def _mock_tenant_currency(_tenant_id):
        return "EUR", "€"
    monkeypatch.setattr(spa_dining_router, "get_tenant_currency", _mock_tenant_currency)

    async def transaction(*, callback, **kwargs):
        return await callback(None)

    async def post_charge(db, tenant, source, actor, *, session):
        return {"charge": {"id": "charge", "folio_id": "actual-folio", "total": source["gross"]}}

    monkeypatch.setattr(spa_dining_router, "with_resource_locks", transaction)
    monkeypatch.setattr(spa_dining_router, "post_source_charge", post_charge)

    # Mock the SPA conflict checking from domains/spa/router.py
    async def _mock_check_spa_conflict(tenant_id, therapist_id, room_id, start, end, **kwargs):
        # Scan spa_appointments
        for doc in fake_db.spa_appointments.docs.values():
            if doc.get("tenant_id") == tenant_id and doc.get("status") in ("scheduled", "in_progress"):
                doc_start = datetime.fromisoformat(doc["starts_at"])
                doc_end = datetime.fromisoformat(doc["ends_at"])
                if doc_start < end and doc_end > start:
                    if therapist_id and doc.get("therapist_id") == therapist_id:
                        return "Terapist çakışması"
                    if room_id and doc.get("room_id") == room_id:
                        return "Oda çakışması"
        return None

    monkeypatch.setattr(spa_dining_router, "_check_spa_conflict", _mock_check_spa_conflict)

    app = FastAPI()
    app.include_router(spa_dining_api_router)

    from core.security import get_current_user
    async def _admin_user():
        return SimpleNamespace(
            id="u1", username="admin",
            tenant_id=TENANT_ID, role="admin",
            granted_permissions=None,
        )
    app.dependency_overrides[get_current_user] = _admin_user



    with TestClient(app) as client:
        result = client.post("/api/spa-dining/packages/pkg_zen_dine/tax-tariffs", json={
            "valid_from": "2026-06-01", "currency": "EUR", "spa_gross": "1920",
            "spa_vat_rate": "20", "dining_vat_rate": "10", "reference": "Synthetic package tariff for this test"})
        assert result.status_code == 201, result.text
        yield SimpleNamespace(client=client, db=fake_db, app=app)


def test_list_packages(env):
    r = env.client.get("/api/spa-dining/packages")
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["packages"]) == 2
    assert data["packages"][0]["id"] == "pkg_zen_dine"
    assert data["packages"][0]["currency"] == "EUR"
    assert data["currency"] == "EUR"


@pytest.mark.parametrize("role", ["admin", "front_desk"])
def test_create_package_booking_happy_path(env, role):
    from core.security import get_current_user

    env.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        id="u1", username="operator", tenant_id=TENANT_ID, role=role, granted_permissions=None
    )
    assert env.client.get("/api/spa-dining/bookings").status_code == 200
    r = env.client.post(
        "/api/spa-dining/bookings",
        json={
            "package_id": "pkg_zen_dine",
            "spa_therapist_id": _THERAPIST_ID,
            "spa_room_id": _ROOM_ID,
            "dining_outlet_id": _OUTLET_ID,
            "dining_table_number": _TABLE_NUMBER,
            "starts_at": "2026-06-28T16:00:00Z",
            "guest_name": "Alice Smith",
            "guest_phone": "+905555555555",
            "reservation_id": _RESERVATION_ID,
            "charge_to_room": True
        }
    )
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["success"] is True

    # Verify Spa Appt created
    assert len(env.db.spa_appointments.docs) == 1
    spa_appt = list(env.db.spa_appointments.docs.values())[0]
    assert spa_appt["guest_name"] == "Alice Smith"
    assert spa_appt["starts_at"] == "2026-06-28T16:00:00+00:00"
    assert spa_appt["currency"] == "EUR"

    # Verify Table Res created
    assert len(env.db.pos_table_reservations.docs) == 1
    table_res = list(env.db.pos_table_reservations.docs.values())[0]
    assert table_res["guest_name"] == "Alice Smith"
    # Massages ends at 17:00. Gap 30 min. Dining starts at 17:30.
    assert table_res["reservation_time"] == "2026-06-28T17:30:00+00:00"

    assert table_res["table_id"] == "tbl-5" and table_res["res_time"] == "20:30"
    assert table_res["id"] == res["dining_reservation_id"]
    assert env.db.table_layouts.docs["tbl-5"]["status"] == "available"

    # Verify Folio charge created
    assert len(env.db.folio_postings.docs) == 1
    posting = list(env.db.folio_postings.docs.values())[0]
    assert posting["amount"] == 3200.0
    assert posting["reservation_id"] == _RESERVATION_ID
    assert posting["currency"] == "EUR"
    assert posting["folio_id"] == "actual-folio"
    assert spa_appt["package_folio_charge_id"] == posting["folio_charge_id"]

    cross_booking = list(env.db.spa_dining_package_bookings.docs.values())[0]
    assert cross_booking["currency"] == "EUR"


def test_create_package_booking_fails_on_spa_conflict(env):
    # Pre-populate conflicting spa appointment
    env.db.spa_appointments.docs["conflict-spa"] = {
        "id": "conflict-spa",
        "tenant_id": TENANT_ID,
        "starts_at": "2026-06-28T16:00:00+00:00",
        "ends_at": "2026-06-28T17:00:00+00:00",
        "therapist_id": _THERAPIST_ID,
        "status": "scheduled"
    }

    r = env.client.post(
        "/api/spa-dining/bookings",
        json={
            "package_id": "pkg_zen_dine",
            "spa_therapist_id": _THERAPIST_ID,
            "spa_room_id": _ROOM_ID,
            "dining_outlet_id": _OUTLET_ID,
            "dining_table_number": _TABLE_NUMBER,
            "starts_at": "2026-06-28T16:00:00Z",
            "guest_name": "Alice Smith"
        }
    )
    assert r.status_code == 409
    assert "SPA Kaynak Çakışması" in r.json()["detail"]


def test_create_package_booking_fails_on_dining_conflict(env):
    # Pre-populate conflicting dining table reservation
    env.db.table_reservations.docs["conflict-tbl"] = {
        "id": "conflict-tbl",
        "tenant_id": TENANT_ID,
        "outlet_id": _OUTLET_ID,
        "table_number": _TABLE_NUMBER,
        "reservation_time": "2026-06-28T17:30:00+00:00",
        "guest_name": "Bob",
        "status": "confirmed"
    }

    r = env.client.post(
        "/api/spa-dining/bookings",
        json={
            "package_id": "pkg_zen_dine",
            "spa_therapist_id": _THERAPIST_ID,
            "spa_room_id": _ROOM_ID,
            "dining_outlet_id": _OUTLET_ID,
            "dining_table_number": _TABLE_NUMBER,
            "starts_at": "2026-06-28T16:00:00Z",
            "guest_name": "Alice Smith"
        }
    )
    assert r.status_code == 409
    assert "Restoran Masa Çakışması" in r.json()["detail"]


def test_front_desk_can_read_but_cannot_set_package_vat(env):
    from core.security import get_current_user
    env.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(
        tenant_id=TENANT_ID, role="front_desk", id="reception", granted_permissions=None)
    assert not env.client.get("/api/spa-dining/packages").json()["can_manage_tariffs"]
    assert env.client.post("/api/spa-dining/packages/pkg_zen_dine/tax-tariffs", json={
        "valid_from": "2026-06-28", "currency": "EUR", "spa_gross": 1920, "spa_vat_rate": 0,
        "dining_vat_rate": 0, "reference": "Synthetic receptionist test",
    }).status_code == 403


def test_invoice_rounding_exemption_and_missing_tax_are_source_owned():
    from fastapi import HTTPException

    from domains.spa.package_tax import package_breakdown, package_invoice_items
    tariff = {**package_breakdown("10.01", "4.99", "0", "7.5"), "currency": "TRY"}
    assert [(row["net"], row["vat"]) for row in tariff["lines"]] == [(4.99, 0), (4.67, 0.35)]
    charge = {"currency": "TRY", "total": 10.01, "amount": 9.66, "vat_amount": .35, "package_tax": tariff}
    assert [row["total"] for row in package_invoice_items(charge)] == [4.99, 5.02]
    comp = {**charge, "is_complimentary": True, "complimentary_scope": "full", "total": 0, "amount": 0, "vat_amount": 0}
    assert all(row["total"] == row["vat_amount"] == 0 for row in package_invoice_items(comp))
    for invalid in ({**charge, "package_tax": None}, {**charge, "currency": "EUR"}, {**charge, "total": 10}):
        with pytest.raises(HTTPException):
            package_invoice_items(invalid)
