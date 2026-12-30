import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("JWT_SECRET", "unit-test-secret-key-at-least-32-chars!!")

from routers.hotel_services_pkg import invoices
from routers.hotel_services_pkg._common import InvoiceItemSelection


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_args):
        return self

    def __aiter__(self):
        self._iter = iter(self.rows)
        return self

    async def __anext__(self):
        try:
            return next(self._iter)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


class _Collection:
    def __init__(self, rows=None, find_one_result=None):
        self.rows = rows or []
        self.find_one_result = find_one_result
        self.find_queries = []
        self.inserts = []

    def find(self, query, *_args):
        self.find_queries.append(query)
        return _Cursor(self.rows)

    async def find_one(self, *_args):
        return self.find_one_result

    async def insert_one(self, document):
        self.inserts.append(document)
        return SimpleNamespace(inserted_id="invoice-a")

    async def update_one(self, query, update, upsert=False):
        # Minimal upsert: match on every query key against stored inserts.
        for row in self.inserts:
            if all(row.get(k) == v for k, v in query.items()):
                row.update(update.get("$set", {}))
                return SimpleNamespace(matched_count=1, upserted_id=None)
        if upsert:
            row = {**query, **update.get("$set", {}), **update.get("$setOnInsert", {})}
            self.inserts.append(row)
            return SimpleNamespace(matched_count=0, upserted_id="invoice-a")
        return SimpleNamespace(matched_count=0, upserted_id=None)


def _fake_db():
    return SimpleNamespace(
        bookings=_Collection(
            find_one_result={
                "id": "booking-a",
                "tenant_id": "tenant-a",
                "guest_name": "Test Guest",
                "total_amount": 100.0,
                "check_in": "2026-08-15",
                "check_out": "2026-08-16",
            }
        ),
        folio_charges=_Collection(
            rows=[
                {
                    "id": "folio-charge-a",
                    "booking_id": "booking-a",
                    "tenant_id": "tenant-a",
                    "description": "Erken giris",
                    "charge_amount": 12.0,
                    "charge_category": "room_service",
                    "created_at": "2026-08-15T10:00:00Z",
                    "voided": False,
                },
                {
                    "id": "voided-charge",
                    "amount": 999.0,
                    "voided": True,
                },
            ]
        ),
        extra_charges=_Collection(
            rows=[
                {
                    "id": "extra-charge-a",
                    "booking_id": "booking-a",
                    "tenant_id": "tenant-a",
                    "description": "Minibar",
                    "total": 8.0,
                    "category": "minibar",
                    "created_at": "2026-08-15T11:00:00Z",
                    "voided": False,
                },
                {
                    "id": "folio-charge-a",
                    "description": "Duplicate migration row",
                    "amount": 12.0,
                    "voided": False,
                },
            ]
        ),
        hotel_settings=_Collection(
            find_one_result={
                "hotel_name": "Test Hotel",
                "currency_symbol": "TL",
            }
        ),
        payments=_Collection(
            rows=[
                {
                    "id": "payment-a",
                    "booking_id": "booking-a",
                    "tenant_id": "tenant-a",
                    "amount": 20.0,
                    "method": "cash",
                    "created_at": "2026-08-15T12:00:00Z",
                    "voided": False,
                },
                {
                    "id": "voided-payment",
                    "booking_id": "booking-a",
                    "tenant_id": "tenant-a",
                    "amount": 500.0,
                    "method": "cash",
                    "created_at": "2026-08-15T12:05:00Z",
                    "voided": True,
                },
            ]
        ),
        tenants=_Collection(),
        guests=_Collection(),
        invoices=_Collection(),
    )


def _user():
    return SimpleNamespace(
        id="user-a",
        tenant_id="tenant-a",
        role="manager",
        name="Test Operator",
    )


@pytest.mark.asyncio
async def test_existing_window_debt_allocation_is_not_an_invoice_candidate(monkeypatch):
    database = _fake_db()
    database.folio_charges.rows.extend([{'id': f'allocation-{sign}', 'allocation_id': 'allocation',
        'charge_category': 'split_adjustment', 'amount': 60 * sign} for sign in [-1, 1]])
    monkeypatch.setattr(invoices, 'db', database)
    result = await invoices.get_invoice_charges('booking-a', current_user=_user())
    assert {item['id'] for item in result['charges']} == {'accommodation', 'folio-charge-a', 'extra-charge-a'}
    assert sum(item['amount'] for item in result['charges']) == 120


@pytest.mark.asyncio
async def test_invoice_charge_list_uses_durable_charge_collections(monkeypatch):
    database = _fake_db()
    monkeypatch.setattr(invoices, "db", database)

    result = await invoices.get_invoice_charges("booking-a", current_user=_user())

    assert [item["id"] for item in result["charges"]] == [
        "accommodation",
        "folio-charge-a",
        "extra-charge-a",
    ]
    assert [item["amount"] for item in result["charges"]] == [100.0, 12.0, 8.0]
    assert database.folio_charges.find_queries[0]["tenant_id"] == "tenant-a"
    assert database.folio_charges.find_queries[0]["voided"] == {"$ne": True}


@pytest.mark.asyncio
async def test_invoice_charge_list_does_not_double_count_posted_room_charges(monkeypatch):
    database = _fake_db()
    database.folio_charges.rows.insert(
        0,
        {
            "id": "nightly-room-charge-a",
            "booking_id": "booking-a",
            "tenant_id": "tenant-a",
            "description": "Room charge - 2026-08-15",
            "charge_amount": 100.0,
            "charge_category": "room",
            "charge_type": "room_charge",
            "created_at": "2026-08-15T23:59:00Z",
            "voided": False,
        },
    )
    monkeypatch.setattr(invoices, "db", database)

    result = await invoices.get_invoice_charges("booking-a", current_user=_user())

    assert [item["id"] for item in result["charges"]] == [
        "nightly-room-charge-a",
        "folio-charge-a",
        "extra-charge-a",
    ]
    assert sum(item["amount"] for item in result["charges"]) == 120.0
    assert all(item["id"] != "accommodation" for item in result["charges"])


@pytest.mark.asyncio
async def test_generated_invoice_total_matches_selected_durable_charges(monkeypatch):
    database = _fake_db()
    monkeypatch.setattr(invoices, "db", database)

    result = await invoices.generate_custom_invoice(
        "booking-a",
        InvoiceItemSelection(selected_charge_ids=["folio-charge-a", "extra-charge-a"]),
        current_user=_user(),
        _perm=None,
    )

    assert result["success"] is True
    assert result["total"] == 20.0
    assert "Erken giris" in result["invoice_html"]
    assert "Minibar" in result["invoice_html"]
    assert "Duplicate migration row" not in result["invoice_html"]
    assert database.invoices.inserts[0]["item_count"] == 2


@pytest.mark.asyncio
async def test_reprinting_the_same_selection_reuses_the_invoice_record(monkeypatch):
    database = _fake_db()
    monkeypatch.setattr(invoices, "db", database)

    async def _find_existing(query, *_args):
        for row in database.invoices.inserts:
            if all(row.get(k) == v for k, v in query.items()):
                return row
        return None

    database.invoices.find_one = _find_existing
    selection = InvoiceItemSelection(selected_charge_ids=["folio-charge-a", "extra-charge-a"])
    first = await invoices.generate_custom_invoice("booking-a", selection, current_user=_user(), _perm=None)
    second = await invoices.generate_custom_invoice("booking-a", selection, current_user=_user(), _perm=None)

    assert len(database.invoices.inserts) == 1
    assert second["invoice_number"] == first["invoice_number"]


@pytest.mark.asyncio
async def test_generated_invoice_rejects_stale_charge_selection_without_write(monkeypatch):
    database = _fake_db()
    monkeypatch.setattr(invoices, "db", database)

    with pytest.raises(HTTPException) as exc:
        await invoices.generate_custom_invoice(
            "booking-a",
            InvoiceItemSelection(selected_charge_ids=["folio-charge-a", "missing-charge"]),
            current_user=_user(),
            _perm=None,
        )

    assert exc.value.status_code == 409
    assert exc.value.detail == "Invoice charge selection changed; refresh and try again"
    assert database.invoices.inserts == []


@pytest.mark.asyncio
async def test_invoice_pdf_excludes_voided_payments(monkeypatch):
    database = _fake_db()
    monkeypatch.setattr(invoices, "db", database)

    result = await invoices.generate_invoice_pdf(
        "booking-a",
        current_user=_user(),
    )

    assert result["total_payments"] == 20.0
    assert result["balance"] == 100.0
    assert "500.00" not in result["invoice_html"]


@pytest.mark.parametrize(
    ("charge", "expected"),
    [
        ({"service_date": "2026-12-27", "business_date": "2026-12-28", "created_at": "2026-12-30T08:00:00Z"}, "2026-12-27"),
        ({"business_date": "2026-12-28", "posted_at": "2026-12-30T08:00:00Z"}, "2026-12-28"),
        ({"posted_at": "2026-12-30T08:00:00Z", "created_at": "2026-12-31T08:00:00Z"}, "2026-12-30"),
        ({"created_at": "2026-08-15T10:00:00Z"}, "2026-08-15"),
        ({}, ""),
    ],
)
def test_invoice_line_carries_the_service_day_not_the_entry_time(charge, expected):
    assert invoices._invoice_charge_item({"id": "c", "amount": 1.0, **charge})["date"] == expected
