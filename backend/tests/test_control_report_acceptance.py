"""Synthetic acceptance of the report catalogue without a live hotel."""
from datetime import date
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from openpyxl import load_workbook

from modules.pms_core import report_close_snapshots as archive
from routers.reports_pkg import control_reports as api
from shared_kernel.gl_posting import compute_journal_entry_hash

pytest_plugins = ("tests.test_report_ledger_mongo_acceptance",)
USER = SimpleNamespace(tenant_id="A")
DAY = date(2026, 11, 14)
PREVIOUS = date(2026, 11, 13)


@pytest.fixture(autouse=True)
def report_context(ledger_db, monkeypatch):
    monkeypatch.setattr(api, "get_system_db", lambda: ledger_db)
    monkeypatch.setattr(api, "get_tenant_currency", AsyncMock(return_value=("TRY", "₺")))
    monkeypatch.setattr(archive, "get_tenant_currency", AsyncMock(return_value=("TRY", "₺")))


async def report(key, first=DAY, last=DAY, **kwargs):
    args = {"output": "json", "snapshot": None, "department": None, "workspace": None, **kwargs}
    return await api.get_control_report(key, first, last, user=USER, _perm=None, **args)


async def test_catalogue_all_reports_readable_without_history(ledger_db):
    await ledger_db.tenant_settings.insert_one({"tenant_id": "A", "business_date": str(DAY)})
    catalogue = await api.control_catalogue(user=USER, _perm=None)
    assert len(catalogue["reports"]) == 11
    for item in catalogue["reports"]:
        data = await report(item["key"])
        assert data["title"] == item["title"] and data["currency"] == "TRY"
        assert len(data["snapshot"]) == 64
        if item["key"] in {"subledger_history", "booking_pace", "closing_ledger"}:
            assert data["issues"] and data["rows"] == []


async def test_financial_sources_tax_filters_exports_and_changed_snapshot(ledger_db):
    db = ledger_db
    await db.currency_rates.insert_many([
        {"tenant_id": "A", "id": "day-rate", "from_currency": "EUR", "to_currency": "TRY",
            "effective_date": str(DAY), "created_at": "2026-11-14T00:00:00Z", "rate": 50},
        {"tenant_id": "A", "id": "late-rate", "from_currency": "EUR", "to_currency": "TRY",
            "effective_date": str(DAY), "created_at": "2026-11-15T00:00:00Z", "rate": 70},
    ])
    charge = {"tenant_id": "A", "id": "sale", "booking_id": "bk", "description": "=1+1", "currency": "EUR",
        "business_date": str(DAY), "service_date": str(PREVIOUS), "posted_at": "2026-11-14T12:00:00Z",
        "category": "room", "total": 12, "amount": 10, "vat_amount": 2, "tax_inclusive": True,
        "tax_breakdown": {"vat": 2}}
    await db.folio_charges.insert_many([charge, {**charge, "tenant_id": "B", "total": 1000},
        {**charge, "id": "no-tax", "category": "laundry", "currency": "TRY", "vat_amount": None, "tax_breakdown": None}])
    await db.payments.insert_many([
        {"tenant_id": "A", "id": "advance", "booking_id": "bk", "business_date": str(DAY),
            "currency": "TRY", "amount": 40, "payment_type": "prepayment", "method": "cash"},
        {"tenant_id": "A", "id": "receipt", "booking_id": "bk", "business_date": str(DAY),
            "currency": "TRY", "amount": 99, "method": "cash"},
        {"tenant_id": "A", "id": "refund", "booking_id": "bk", "original_payment_id": "advance",
            "business_date": str(DAY), "currency": "TRY", "amount": -10, "payment_type": "refund", "method": "cash"},
    ])
    await db.security_fund_operations.insert_many([
        {"_id": "held", "tenant_id": "A", "fund_id": "f", "business_date": str(DAY), "currency": "TRY",
            "amount_minor": 5000, "action": "received"},
        {"_id": "applied", "tenant_id": "A", "fund_id": "f", "business_date": str(DAY), "currency": "TRY",
            "amount_minor": 2000, "action": "apply"},
    ])
    funds = await report("fund_movements")
    assert {row["source_id"]: row["amount"] for row in funds["rows"]} == {"advance": 40, "refund": -10, "held": 50, "applied": -20}
    tax = await report("tax_detail")
    assert next(row for row in tax["rows"] if row["source_id"] == "no-tax")["vat"] is None
    selected = await report("tax_detail", department="room")
    row, = selected["rows"]
    assert (row["amount"], row["net"], row["vat"], row["service_date"], row["rate_evidence"]) == (600, 500, 100, str(PREVIOUS), "day-rate")
    assert selected["snapshot"] != tax["snapshot"]
    xlsx = await report("tax_detail", department="room", output="xlsx", snapshot=selected["snapshot"])
    book = load_workbook(BytesIO(xlsx.body), read_only=True)
    rows = list(book["Kaynak hareketleri"].iter_rows())
    by_label = {value.value: rows[1][index] for index, value in enumerate(rows[0])}
    assert by_label["Tutar"].value == row["amount"]
    assert by_label["Açıklama"].value == "=1+1" and by_label["Açıklama"].data_type == "s"
    assert selected["snapshot"] in list(book["Özet"].values)[3]
    pdf = await report("tax_detail", department="room", output="pdf", snapshot=selected["snapshot"])
    assert pdf.body.startswith(b"%PDF-")
    await db.folio_charges.update_one({"tenant_id": "A", "id": "sale"}, {"$set": {"description": "updated"}})
    with pytest.raises(HTTPException) as exc:
        await report("tax_detail", department="room", output="xlsx", snapshot=selected["snapshot"])
    assert exc.value.status_code == 409


async def test_archived_booking_pace_and_subledger_are_immutable(ledger_db):
    db = ledger_db
    await db.tenant_settings.insert_one({"tenant_id": "A", "business_date": "2026-11-15"})
    await db.rooms.insert_one({"tenant_id": "A", "id": "room", "room_type": "Standard"})
    await db.night_audit_runs.insert_many([
        {"tenant_id": "A", "id": "prior", "business_date": str(PREVIOUS), "status": "completed"},
        {"tenant_id": "A", "id": "current", "business_date": str(DAY), "status": "completed"},
    ])
    await archive.capture_close_reports(db, "A", str(PREVIOUS), "prior")
    await db.bookings.insert_one({"tenant_id": "A", "id": "bk", "room_id": "room", "room_type": "Standard",
        "check_in": "2026-11-15", "check_out": "2026-11-16", "status": "confirmed", "total_amount": 100, "currency": "TRY"})
    await db.deposits.insert_one({"tenant_id": "A", "id": "deposit", "status": "received",
        "amount": 30, "applied_amount": 10, "currency": "TRY", "business_date": str(DAY)})
    await db.folios.insert_one({"tenant_id": "A", "id": "unvalued", "status": "open",
        "currency": "USD", "opening_balance": 10, "opening_balance_date": str(DAY)})
    await archive.capture_close_reports(db, "A", str(DAY), "current")
    await db.bookings.update_one({"id": "bk"}, {"$set": {"status": "cancelled"}})
    await db.deposits.update_one({"id": "deposit"}, {"$set": {"status": "refunded"}})
    await archive.capture_close_reports(db, "A", str(DAY), "current")
    result = await report("booking_pace", date(2026, 11, 15), date(2026, 11, 15))
    row, = result["rows"]
    assert (row["otb"], row["pickup_1"], row["pickup_7"]) == (1, 1, None)
    result = await report("subledger_history")
    deposit = next(row for row in result["rows"] if row["source_id"] == "deposit")
    assert (deposit["opening"], deposit["amount"], deposit["closing"]) == (0, 20, 20)
    totals = {row["label"]: row for row in result["totals"]}
    assert totals["Misafir folyosu"]["closing"] is None
    assert totals["Rezervasyon avansı"]["closing"] == 20
    packet = await report("closing_packet")
    assert not packet["rows"][0]["archive"] and packet["rows"][0]["pace_archive"]


async def test_booking_pace_distinguishes_sellable_capacity_from_remaining_rooms(ledger_db):
    await ledger_db.tenant_settings.insert_one({"tenant_id": "A", "business_date": "2026-11-15"})
    # Use the records already stored by older closures, without a remaining-capacity field.
    await ledger_db.night_audit_runs.insert_one({"tenant_id": "A", "id": "closing", "business_date": str(DAY), "status": "completed"})
    stay_nights = [
        {"date": "2026-11-15", "booked_rooms": 7, "block_rooms": 2, "total_occupied_rooms": 9, "available_rooms": 12},
        {"date": "2026-11-16", "booked_rooms": 13, "block_rooms": 2, "total_occupied_rooms": 15, "available_rooms": 12},
        {"date": "2026-11-17", "booked_rooms": 8, "block_rooms": 0, "total_occupied_rooms": None, "available_rooms": 12},
        {"date": "2026-11-18", "booked_rooms": 8, "block_rooms": 2, "total_occupied_rooms": 10, "available_rooms": 10},
    ]
    await ledger_db.report_close_snapshots.insert_one({"tenant_id": "A", "run_id": "closing",
        "business_date": str(DAY), "otb": stay_nights})
    first, last = date(2026, 11, 15), date(2026, 11, 18)
    result = await report("booking_pace", first, last)
    assert [(row["available"], row["remaining_rooms"], row["overbooked_rooms"]) for row in result["rows"]] == [
        (12, 3, 0), (12, 0, 3), (12, None, None), (10, 0, 0),
    ]
    assert any("kapasite aşımı" in issue for issue in result["issues"])
    excel = await report("booking_pace", first, last, output="xlsx", snapshot=result["snapshot"])
    sheet = load_workbook(BytesIO(excel.body))["Kaynak hareketleri"]
    labels, first_row, second_row, third_row, *_ = list(sheet.values)
    assert dict(zip(labels, first_row, strict=True))["Kalan satılabilir oda"] == 3
    assert dict(zip(labels, second_row, strict=True))["Kapasite aşımı"] == 3
    assert dict(zip(labels, third_row, strict=True))["Kalan satılabilir oda"] is None


async def test_ledger_includes_close_bridge_but_excludes_later_corrections(ledger_db):
    db = ledger_db
    await db.night_audit_runs.insert_many([
        {"tenant_id": "A", "id": "prior", "business_date": str(PREVIOUS), "status": "completed",
         "completed_at": "2026-11-13T23:00:00+00:00", "gl_bridge_status": "posted", "gl_journal_entry_id": "open"},
        {"tenant_id": "A", "id": "current", "business_date": str(DAY), "status": "completed",
         "completed_at": "2026-11-14T23:00:00+00:00", "gl_bridge_status": "posted", "gl_journal_entry_id": "close"},
    ])
    for identifier, day, created, debit in (
        ("open", PREVIOUS, "2026-11-13T23:00:01Z", 4000),
        ("close", DAY, "2026-11-14T23:00:01Z", 1000),
        ("later", DAY, "2026-11-14T23:00:02Z", 10000),
    ):
        posting = {"tenant_id": "A", "id": identifier, "date": str(day), "created_at": created,
            "status": "posted", "lines": [{"account_code": "120", "debit_minor": debit, "credit_minor": 0}]}
        await db.gl_journal_entries.insert_one({**posting, "entry_hash": compute_journal_entry_hash(posting)})
    ledger = await report("closing_ledger")
    row, = ledger["rows"]
    assert row["source_id"] == "close"
    total = next(value for value in ledger["totals"] if value["label"].startswith("120"))
    assert (total["opening"], total["debit"], total["closing"]) == (40, 10, 50)
    assert ledger["issues"] == ["Bu döneme sonradan işlenen fişler ilk kapanış bakiyesinden çıkarıldı."]


async def test_management_channel_mice_and_workload_report_source_acceptance(ledger_db):
    db = ledger_db
    await db.tenant_settings.insert_one({"tenant_id": "A", "business_date": "2026-11-30"})
    await db.rooms.insert_one({"tenant_id": "A", "id": "r1", "room_type": "Std"})
    await db.bookings.insert_one({"tenant_id": "A", "id": "bk", "source": "Direct", "room_id": "r1", "room_type": "Std",
        "status": "checked_out", "check_in": str(DAY), "check_out": "2026-11-15", "created_at": "2026-10-27",
        "commission_pct": 10, "group_block_id": "block"})
    await db.bookings.insert_many([
        {"tenant_id": "A", "id": "imported", "channel": "exely", "booking_source": "ota_import",
         "source": {"provider": "exely", "external_reservation_id": "EXT-1"}, "status": "cancelled", "cancelled_at": str(DAY)},
        {"tenant_id": "A", "id": "legacy-import", "source": {"provider": "exely", "external_reservation_id": "EXT-2"},
         "status": "cancelled", "cancelled_at": str(DAY)},
    ])
    await db.group_blocks.insert_one({"tenant_id": "A", "id": "block", "status": "confirmed",
        "check_in": str(DAY), "check_out": "2026-11-15", "total_rooms": 2})
    await db.folio_charges.insert_many([
        {"tenant_id": "A", "id": "room", "booking_id": "bk", "business_date": str(DAY), "category": "room",
            "amount": 100, "total": 110, "currency": "TRY", "tax_breakdown": {"vat": 10}},
        {"tenant_id": "A", "id": "banquet", "mice_event_id": "event", "business_date": str(DAY), "category": "mice",
            "amount": 500, "total": 600, "currency": "TRY", "tax_breakdown": {"vat": 100}},
    ])
    await db.mice_events.insert_one({"tenant_id": "A", "id": "event", "start_date": str(DAY), "end_date": str(DAY),
        "status": "completed", "currency": "TRY", "totals": {"grand_total": 720, "tax_total": 120},
        "actuals": {"costs": [{"quantity": 2, "unit_cost": 100}], "costs_complete": True}})
    await db.housekeeping_tasks.insert_many([
        {"tenant_id": "A", "id": "clean", "status": "completed", "completed_at": str(DAY),
            "task_type": "cleaning", "assigned_to": "Personel 1", "duration_minutes": 24},
        {"tenant_id": "A", "id": "inspect", "status": "completed", "completed_at": str(DAY),
            "task_type": "inspection", "assigned_to": "Personel 1"},
        {"tenant_id": "B", "id": "other", "status": "completed", "completed_at": str(DAY), "duration_minutes": 200},
    ])
    await db.finance_budgets.insert_one({"tenant_id": "A", "period": "2026-11", "kind": "revenue",
        "category": "room", "budget_amount": 500, "currency": "TRY"})
    await db.agency_statements.insert_one({"tenant_id": "A", "id": "statement", "agency_id": "agency",
        "status": "agreed", "revision": 3, "agreements": {"hotel": 3, "agency": 3},
        "period_start": str(DAY), "period_end": str(DAY), "currency": "TRY",
        "lines": [{"booking_id": "bk", "gross": 110, "commission": 15, "platform_fee": 2, "net_to_hotel": 95}]})

    channel = await report("channel_margin")
    posted = next(row for row in channel["rows"] if row["action"] == "İşlenen oda geliri")
    agreed = next(row for row in channel["rows"] if row["action"] == "İki taraf onaylı ekstre")
    assert (posted["amount"], posted["estimated_fee"], posted["lead_days"]) == (100, 10, 18)
    assert (agreed["fee"], agreed["platform_fee"], agreed["net"]) == (15, 2, 95)
    cancelled = [row for row in channel["rows"] if row["action"] == "Rezervasyon iptali"]
    assert len(cancelled) == 2 and all(row["channel"] == "exely" for row in cancelled)
    assert next(row for row in channel["totals"] if row["label"] == "exely")["cancelled_count"] == 2
    management = await report("management_results", date(2026, 11, 1), date(2026, 11, 30))
    month = next(row for row in management["totals"] if row["label"] == "Ay başından")
    assert (month["amount"], month["budgeted_actual"], month["budget"], month["variance"], month["gl_amount"]) == (
        600, 100, 500, -400, None,
    )
    group = await report("group_events")
    block = next(row for row in group["rows"] if row["source_id"] == "block")
    event = next(row for row in group["rows"] if row["source_id"] == "event")
    assert (block["block_rooms"], block["booked"], block["available"], block["amount"]) == (2, 1, 1, 100)
    assert (event["amount"], event["event_cost"], event["event_contribution"]) == (500, 200, 300)
    operations = await report("operations_productivity")
    worker, = operations["totals"]
    assert (worker["count"], worker["timed_count"], worker["minutes"]) == (2, 1, 24)
    assert next(row for row in operations["rows"] if row["source"] == "Oda envanteri")["available"] is None


async def test_management_budget_scope_is_checked_per_month(ledger_db):
    await ledger_db.tenant_settings.insert_one({"tenant_id": "A", "business_date": "2026-11-30"})
    for day, amounts in (("2026-10-25", {"room": 100, "food": 20}), ("2026-11-14", {"room": 90, "food": 80, "beverage": 40})):
        await ledger_db.folio_charges.insert_many([
            {"tenant_id": "A", "id": f"{day}-{category}", "business_date": day, "category": category,
             "amount": amount, "total": amount, "currency": "TRY", "tax_breakdown": {"vat": 0}}
            for category, amount in amounts.items()
        ])
    october = {"tenant_id": "A", "period": "2026-10", "kind": "revenue", "category": "rooms", "budget_amount": 200, "currency": "TRY"}
    november = {**october, "period": "2026-11", "category": "fnb", "budget_amount": 110}
    await ledger_db.finance_budgets.insert_many([october, november])
    first, last = date(2026, 10, 1), date(2026, 11, 30)
    report_data = await report("management_results", first, last)
    selected = next(row for row in report_data["totals"] if row["label"] == "Seçilen dönem")
    assert (selected["amount"], selected["budgeted_actual"], selected["budget"], selected["variance"]) == (330, 220, 310, -90)
    assert any(column["key"] == "budgeted_actual" and column["money"] for column in report_data["totals_columns"])
    await ledger_db.finance_budgets.insert_one({**november, "_id": "overlap", "category": "food"})
    report_data = await report("management_results", first, last)
    selected = next(row for row in report_data["totals"] if row["label"] == "Seçilen dönem")
    assert (selected["amount"], selected["budgeted_actual"], selected["variance"]) == (330, None, None)
    assert any("çakışan" in issue for issue in report_data["issues"])


async def test_scheduled_control_link_checks_recipient_role_and_full_scope(ledger_db, monkeypatch):
    from routers import report_scheduler as scheduler

    await ledger_db.users.insert_many([
        {"tenant_id": "A", "email": "finance@example.com", "role": "admin"},
        {"tenant_id": "A", "email": "disabled@example.com", "role": "admin", "is_active": False},
        {"tenant_id": "A", "email": "staff@example.com", "role": "housekeeping"},
        {"tenant_id": "B", "email": "other@example.com", "role": "admin"},
    ])
    monkeypatch.setattr(scheduler, "db", ledger_db)
    monkeypatch.setenv("PUBLIC_APP_URL", "https://hotel.example.com")
    schedule = {"report_type": "closing_packet", "format": "link", "recipients": ["finance@example.com"]}
    scheduler._validate_schedule_fields(schedule)
    await scheduler._require_control_recipients("A", schedule)
    for email in ("disabled@example.com", "staff@example.com", "other@example.com"):
        with pytest.raises(HTTPException) as exc:
            await scheduler._require_control_recipients("A", {**schedule, "recipients": [email]})
        assert exc.value.status_code == 422
    with pytest.raises(HTTPException):
        scheduler._validate_schedule_fields({**schedule, "format": "pdf"})
    assert scheduler._resolve_app_url("id", "closing_packet", {"start_date": str(PREVIOUS), "end_date": str(DAY)}, "A") == (
        "https://hotel.example.com/app/raporlar?section=closing_packet&start=2026-11-13&end=2026-11-14&workspace=A")
    with pytest.raises(HTTPException) as exc:
        await report("closing_packet", workspace="B")
    assert exc.value.status_code == 409
