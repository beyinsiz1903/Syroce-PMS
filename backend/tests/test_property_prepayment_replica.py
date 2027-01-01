"""A prepaid guest moved to a sister hotel is charged once and reported once."""

import os
import uuid
from types import SimpleNamespace

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

from core.booking_payment_state import collected_amount, payment_state
from core.integrations.operational_gl_bridge import SourceValuationRequired, post_night_audit_daily_to_gl
from modules.platform_scaling import property_prepayment as service
from modules.pms_core.module_scope_service import _is_stock_request
from modules.pms_core.reporting_financials import effective_collection, effective_folio_payment
from modules.pms_core.user_access_policy import enforce_request_access
from routers import hotel_network

DAY = "2027-01-01"


@pytest_asyncio.fixture
async def db(monkeypatch):
    uri = os.getenv("POS_TEST_MONGO_URI")
    if not uri:
        pytest.fail("POS_TEST_MONGO_URI (local replica set) is required")
    client = AsyncIOMotorClient(uri)
    name = f"prepayment_test_{uuid.uuid4().hex[:10]}"
    database = client[name]

    async def refresh(*_args):
        return None

    async def stamp(_db, _tenant, payment):
        payment["business_date"] = DAY

    monkeypatch.setattr(service, "_refresh", refresh)
    monkeypatch.setattr("core.business_date_service.stamp_open_business_date", stamp)

    async def number(_tenant):
        return "F-1"

    monkeypatch.setattr("core.utils.generate_folio_number", number)
    yield database
    await client.drop_database(name)
    client.close()


async def _post(db, side, tenant):
    return await service.post_transfer_entry(
        db, side=side, tenant_id=tenant, booking={"id": f"b-{tenant}"}, amount=6000, currency="TRY",
        reference_id="t1", reference="TRF-1", counterparty="Diğer", actor="u")


@pytest.mark.asyncio
async def test_both_sides_settle_folios_without_counting_a_collection(db):
    target = await _post(db, "target", "B")
    source = await _post(db, "source", "A")
    assert effective_folio_payment(target) == 6000
    assert effective_folio_payment(source) == -6000
    assert effective_collection(target) == effective_collection(source) == 0
    assert payment_state(balance=0, payments=[target]) == "paid"
    receipt = {"amount": 6000, "method": "card", "status": "paid"}
    assert collected_amount([receipt, source]) == 6000


@pytest.mark.asyncio
async def test_posting_twice_keeps_one_entry_and_undo_voids_both(db):
    first = await _post(db, "target", "B")
    assert (await _post(db, "target", "B"))["id"] == first["id"]
    await _post(db, "source", "A")
    assert await db.payments.count_documents({}) == 2
    assert await service.void_transfer_entries(db, "t1", reason="Vazgeçti", actor="u") == 2
    assert await db.payments.count_documents({"voided": True}) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("side", "tenant", "expected"), [
    ("target", "B", {"136": 6000.0, "120": -6000.0}),
    ("source", "A", {"336": -6000.0, "120": 6000.0}),
])
async def test_day_end_journal_shows_the_debt_between_hotels(db, side, tenant, expected):
    await _post(db, side, tenant)
    await db.gl_operational_mappings.insert_one({"tenant_id": tenant, "enabled": True})
    await db.night_audit_runs.insert_one({"tenant_id": tenant, "id": "run"})
    with pytest.raises(SourceValuationRequired, match="mahsup hesabı"):
        await post_night_audit_daily_to_gl(db, tenant, DAY, run_id="run")
    for code, kind in (("120", "asset"), ("136", "asset"), ("336", "liability")):
        await db.gl_accounts.insert_one({"tenant_id": tenant, "code": code, "name": code, "type": kind, "active": True})
    result = await post_night_audit_daily_to_gl(db, tenant, DAY, run_id="run")
    balances = {line["account_code"]: float(line.get("debit") or 0) - float(line.get("credit") or 0) for line in result["entry"]["lines"]}
    assert balances == expected
    assert result["payment_total"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(("paid", "collect_by", "allowed"), [
    (6000, "source_hotel", True), (0, "target_hotel", True),
    (0, "source_hotel", False), (3000, "source_hotel", False), (6000, "target_hotel", False),
])
async def test_referral_must_match_who_really_collected(db, monkeypatch, paid, collect_by, allowed):
    monkeypatch.setattr(hotel_network, "db", db)
    await db.bookings.insert_one({"id": "b", "tenant_id": "A", "total_amount": 6000, "currency": "TRY"})
    if paid:
        await db.payments.insert_one({"id": "p", "tenant_id": "A", "booking_id": "b", "amount": paid, "method": "card", "currency": "TRY", "status": "paid"})
    if allowed:
        assert await hotel_network._check_source_money("A", "b", collect_by) == paid
    else:
        with pytest.raises(hotel_network.HTTPException) as error:
            await hotel_network._check_source_money("A", "b", collect_by)
        assert error.value.status_code == 409


def _user(role):
    from models.schemas import User

    return User(id="u", tenant_id="t", email="a@example.com", name="Test", role=role)


@pytest.mark.parametrize(("role", "path", "allowed"), [
    ("front_desk", "/api/platform/multi-property/transfer-reservation", True),
    ("housekeeping", "/api/platform/multi-property/transfer-reservation", False),
    ("finance", "/api/platform/multi-property/transfers", True),
    ("front_desk", "/api/platform/multi-property/team", False),
    ("procurement", "/api/accounting/inventory", True),
    ("procurement", "/api/accounting/invoices", False),
])
def test_page_gate_matches_the_department(role, path, allowed):
    if allowed:
        enforce_request_access(_user(role), path, "GET")
    else:
        with pytest.raises(hotel_network.HTTPException):
            enforce_request_access(_user(role), path, "GET")


def test_stock_exception_covers_stock_addresses_only():
    request = lambda path: SimpleNamespace(url=SimpleNamespace(path=path))  # noqa: E731
    assert _is_stock_request(request("/api/accounting/inventory/transfers"), _user("procurement"))
    assert not _is_stock_request(request("/api/accounting/inventory-report"), _user("procurement"))
    assert not _is_stock_request(request("/api/accounting/inventory"), _user("housekeeping"))


def test_every_hotel_network_endpoint_checks_the_role():
    for route in hotel_network.router.routes:
        assert route.dependencies, route.path


async def _ledger(db, tenant, enabled=True):
    for code, name, kind in (("102", "Bankalar", "asset"), ("136", "Alacak", "asset"), ("336", "Borç", "liability")):
        await db.gl_accounts.insert_one({"id": f"{tenant}-{code}", "tenant_id": tenant, "code": code, "name": name, "type": kind, "active": True})
    await db.gl_operational_mappings.insert_one({"tenant_id": tenant, "enabled": enabled})


def _settlement(**extra):
    return {"id": "s1", "transfer_reference": "TRF-1", "source_property_id": "A", "source_property_name": "Otel A",
            "target_property_id": "B", "target_property_name": "Otel B", "currency_lines": [{"currency": "TRY", "amount": 6000}], **extra}


@pytest.mark.asyncio
async def test_bank_transfer_clears_the_debt_and_the_claim_once(db):
    from core.integrations.operational_gl_bridge import post_chain_settlement_to_gl

    await _ledger(db, "A")
    await _ledger(db, "B")
    for _ in range(2):
        result = await post_chain_settlement_to_gl(db, _settlement(), reference="EFT-9", date=DAY, actor="u")
        assert {side: row["status"] for side, row in result.items()} == {"source": "posted", "target": "posted"}
    entries = {row["tenant_id"]: row async for row in db.gl_journal_entries.find({})}
    assert await db.gl_journal_entries.count_documents({}) == 2

    def booked(tenant):
        return {line["account_code"]: (line.get("debit") or 0) - (line.get("credit") or 0) for line in entries[tenant]["lines"]}

    assert booked("A") == {"336": 6000, "102": -6000}
    assert booked("B") == {"102": 6000, "136": -6000}


@pytest.mark.asyncio
async def test_closure_is_never_booked_at_a_guessed_rate_or_into_closed_books(db):
    from core.integrations.operational_gl_bridge import post_chain_settlement_to_gl

    await _ledger(db, "A")
    await _ledger(db, "B", enabled=False)
    euro = _settlement(currency_lines=[{"currency": "EUR", "amount": 100}])
    result = await post_chain_settlement_to_gl(db, euro, reference="EFT-9", date=DAY, actor="u")
    assert (result["source"]["status"], result["target"]["status"]) == ("manual", "skipped")
    assert await db.gl_journal_entries.count_documents({}) == 0

