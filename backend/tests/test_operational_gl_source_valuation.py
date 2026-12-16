"""Real local Mongo acceptance for append-only, source-bound FX corrections."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from core.integrations import operational_gl_valuation as v
from core.integrations.operational_gl_bridge import DEFAULT_MAPPING, OperationalGLBridgeError, post_direct_pos_to_gl
from shared_kernel.gl_posting import GLPostingError, normalize_journal_lines, post_journal_entry, verify_journal_entry_hash

pytest_plugins = ("tests.test_report_ledger_mongo_acceptance",)
DAY = "2026-10-01"
RATES = {"business_date": DAY, "base_currency": "TRY", "reference": "Synthetic presentation USD50 EUR55, not a market rate", "rates_to_try": {"USD": "50", "EUR": "55"}}
MAPPING = {**DEFAULT_MAPPING, "enabled": True, "security_deposit_account_code": "340"}


def plan(charges=(), payments=(), security=(), valuation=None):
    return v.build_plan(list(charges), list(payments), MAPPING, v.normalized_valuation(DAY, valuation or RATES), security)


@pytest.mark.parametrize('code', ['TRY', 'USD', 'EUR'])
def test_department_separate_vat_matches_aggregate_schema_without_source_mutation(code):
    source = {'id': 'spa', 'currency': code, 'amount': 625, 'total': 750,
              'vat_amount': 125, 'tax_amount': 0, 'tax_breakdown': {'vat': 125}}
    original = deepcopy(source)
    result = plan([source])
    assert source == original
    assert result['lines'] == plan([{**source, 'tax_amount': 125}])['lines']
    tax = next(line for line in result['lines'] if line['account_code'] == MAPPING['tax_account_code'])
    assert tax['credit'] == 125 * {'TRY': 1, 'USD': 50, 'EUR': 55}[code]


@pytest.mark.parametrize('values', [
    {'vat_amount': 124}, {'tax_amount': 1}, {'tax_breakdown': {'vat': 124}},
    {'tax_breakdown': {'vat': 125, 'unknown': 1}},
])
def test_conflicting_department_tax_evidence_still_fails_closed(values):
    source = {'id': 'spa', 'currency': 'TRY', 'total': 750, 'vat_amount': 125,
              'tax_amount': 0, 'tax_breakdown': {'vat': 125}}
    with pytest.raises(v.OperationalValuationError):
        plan([{**source, **values}])


@pytest.mark.parametrize("rate", ["NaN", "Infinity", "-1", "0", "1000001", "55.1234567"])
def test_invalid_rates_fail_closed(rate):
    with pytest.raises(v.OperationalValuationError):
        v.normalized_valuation(DAY, {**RATES, "rates_to_try": {"EUR": rate}})


@pytest.mark.parametrize("day,base", [("2026-10-02", "TRY"), (DAY, "EUR")])
def test_rate_day_and_direction_are_explicit(day, base):
    with pytest.raises(v.OperationalValuationError):
        v.normalized_valuation(DAY, {**RATES, "business_date": day, "base_currency": base})


def test_currency_tax_refund_and_no_nominal_aggregation():
    p = plan([{"id": "t", "currency": "TRY", "total": 110, "tax_amount": 10},
              {"id": "e", "currency": "EUR", "total": 110, "tax_amount": 10}],
             [{"id": "p", "currency": "USD", "amount": 20, "method": "card"},
              {"id": "r", "currency": "USD", "amount": 5, "method": "card", "payment_type": "refund"}])
    assert p["charge_total_try"] == 6160 and p["payment_total_try"] == 750
    normalized, debit, credit = normalize_journal_lines(p["lines"])
    assert debit == credit == 6910
    assert [r["foreign_amount"] for r in normalized if r["account_code"] == "391" and r["currency"] == "EUR"] == [10]
    assert p["payment_by_account_minor"] == {"108": 75000}
    assert plan(list(reversed([{"id": "t", "currency": "TRY", "total": 110, "tax_amount": 10},
                               {"id": "e", "currency": "EUR", "total": 110, "tax_amount": 10}])),
                [{"id": "p", "currency": "USD", "amount": 15, "method": "card"}])["lines"] == p["lines"]


def test_actual_receipt_snapshot_must_match_day_and_cannot_hide_realised_fx():
    payment = {"id": "p", "currency": "USD", "amount": 20, "method": "card", "reporting_amount": 1000,
               "reporting_currency": "TRY", "exchange_rate_date": DAY}
    assert plan(payments=[payment])["payment_total_try"] == 1000
    with pytest.raises(v.OperationalValuationError, match="realised FX"):
        plan(payments=[{**payment, "reporting_amount": 1001}])
    with pytest.raises(v.OperationalValuationError, match="source day"):
        plan(payments=[{**payment, "exchange_rate_date": "2026-10-02"}])


@pytest.mark.parametrize("receipt,expected_account", [(1001, "646"), (999, "656")])
def test_explicit_realised_fx_preserves_native_receivable_and_actual_receipt(receipt, expected_account):
    payment = {"id": "p", "currency": "USD", "amount": 20, "method": "card", "reporting_amount": receipt,
        "reporting_currency": "TRY", "exchange_rate_date": DAY}
    rates = {**RATES, "realised_fx_accounts": {"gain": "646", "loss": "656"}}
    p = plan(payments=[payment], valuation=rates)
    assert p["payment_total_try"] == receipt and p["payment_by_account_minor"] == {"108": receipt * 100}
    assert next(r for r in p["lines"] if r["account_code"] == "120")["credit"] == 1000
    assert p["manifest"]["sources"][0]["realised_fx_minor"] == (receipt - 1000) * 100
    assert any(r["account_code"] == expected_account for r in p["lines"])
    _, debit, credit = normalize_journal_lines(p["lines"])
    assert debit == credit


def test_fully_refunded_different_receipt_rate_keeps_four_source_differences_but_net_zero():
    payments = [{"id": str(i), "currency": code, "method": "card", "amount": amount,
        "reporting_amount": received, "reporting_currency": "TRY", "exchange_rate_date": DAY,
        "payment_type": "refund" if amount < 0 else "deposit"}
        for code, amounts in [("USD", [(100, 5000.01), (-40, 2000), (-60, 3000.01)]),
                              ("EUR", [(100, 5500.01), (-40, 2200), (-60, 3300.01)])]
        for i, (amount, received) in enumerate(amounts)]
    for payment in payments:
        payment["id"] = payment["currency"] + payment["id"]
    p = plan(payments=payments, valuation={**RATES, "realised_fx_accounts": {"gain": "646", "loss": "656"}})
    assert p["payment_total_try"] == 0 and p["lines"] == []
    assert sum(r.get("realised_fx_minor", 0) for r in p["manifest"]["sources"]) == 0
    assert len([r for r in p["manifest"]["sources"] if r.get("realised_fx_minor")]) == 4
    assert len(p["manifest"]["sources"]) == 6


@pytest.mark.parametrize("accounts", [{}, {"gain": "646"}, {"gain": "646", "loss": "646"}, {"gain": "", "loss": "656"}])
def test_invalid_fx_accounts_fail_closed(accounts):
    with pytest.raises(v.OperationalValuationError):
        plan(valuation={**RATES, "realised_fx_accounts": accounts})


async def test_realised_fx_account_validation_replay_source_seal_and_report(ledger_db, monkeypatch):
    from domains.accounting import gl_router
    db = ledger_db
    await seed(db, original=False)
    await db.payments.update_one({"id": "p"}, {"$set": {"reporting_amount": 6051,
        "reporting_currency": "TRY", "exchange_rate_date": DAY}})
    rates = {**RATES, "realised_fx_accounts": {"gain": "646", "loss": "656"}}
    with pytest.raises(v.OperationalValuationError, match="correctly typed"):
        await v.preview_daily_valuation(db, "hotel", "run", rates)
    await db.gl_accounts.insert_many([{"tenant_id": "hotel", "code": "646", "type": "revenue", "normal_balance": "credit", "active": True},
        {"tenant_id": "hotel", "code": "656", "type": "expense", "normal_balance": "debit", "active": True}])
    p = await v.preview_daily_valuation(db, "hotel", "run", rates)
    result = await v.post_daily_valuation(db, "hotel", "run", rates, p["preview_hash"], "operator")
    assert (await v.post_daily_valuation(db, "hotel", "run", rates, p["preview_hash"], "operator"))["entry_id"] == result["entry_id"]
    monkeypatch.setattr(gl_router, "db", db)
    report = await gl_router.operational_reconciliation(DAY, SimpleNamespace(tenant_id="hotel", role="admin"))
    assert report["healthy"] and report["folios"]["gl_total"] == report["folios"]["payment_total"] == 6051
    await db.payments.update_one({"id": "p"}, {"$set": {"reporting_amount": 6052}})
    assert not (await gl_router.operational_reconciliation(DAY, SimpleNamespace(tenant_id="hotel", role="admin")))["healthy"]


@pytest.mark.parametrize("source", [
    {"id": "e", "currency": "EUR", "total": 10},
    {"id": "e", "currency": "EUR", "total": 10, "tax_amount": 11},
    {"id": "e", "currency": "UNKNOWN", "total": 10, "tax_amount": 0},
    {"currency": "EUR", "total": 10, "tax_amount": 0},
])
def test_unknown_tax_currency_or_source_identity_is_not_invented(source):
    with pytest.raises(v.OperationalValuationError):
        plan([source])


def test_security_receipt_refund_application_are_liability_not_revenue_or_double_cash():
    moves = [{"id": action, "fund_id": "f", "booking_id": "b", "currency": "TRY", "method": "cash",
              "action": action, "amount_minor": 10000} for action in ("received", "refund", "apply")]
    p = plan(security=moves)
    assert p["payment_total_try"] == 0 and p["charge_total_try"] == 0
    assert all(r["account_code"] != "600" for r in p["lines"])
    assert p["security_settlement_by_account_minor"] == {"100": 0}
    normalized, debit, credit = normalize_journal_lines(p["lines"])
    assert debit == credit == 300
    with pytest.raises(v.OperationalValuationError, match="realised FX"):
        plan(security=[{**moves[0], "action": "apply", "currency": "USD", "receipt_rate_to_try": "49"}])
    assert normalized


def test_accommodation_tax_is_not_silently_mixed_into_vat():
    source = {"id": "room", "currency": "TRY", "total": 111, "tax_amount": 11, "tax_breakdown": {"vat": 10, "accommodation_tax": 1}}
    with pytest.raises(v.OperationalValuationError, match="accommodation-tax"):
        plan([source])
    p = v.build_plan([source], [], {**MAPPING, "accommodation_tax_account_code": "360"}, v.normalized_valuation(DAY, RATES))
    assert next(r["credit"] for r in p["lines"] if r["account_code"] == "391") == 10
    assert next(r["credit"] for r in p["lines"] if r["account_code"] == "360") == 1


def test_receipt_rounding_is_never_lost_in_group_total():
    rates = {**RATES, "rates_to_try": {"EUR": "1.5"}}
    payments = [{"id": str(i), "currency": "EUR", "amount": .01, "method": "cash", "reporting_amount": .02,
                 "reporting_currency": "TRY", "exchange_rate_date": DAY} for i in range(3)]
    p = plan(payments=payments, valuation=rates)
    assert p["payment_total_try"] == .06
    # A larger rounding gap cannot fit into a GL foreign line's one-cent
    # contract. Reject it instead of inventing a rounding/gain account.
    with pytest.raises(v.OperationalValuationError):
        plan(payments=[{**payments[0], "id": str(i)} for i in range(20)], valuation=rates)


async def test_real_mongo_security_receipt_then_application_conserves_liability(ledger_db):
    db = ledger_db
    await seed(db, original=False)
    await db.security_funds.insert_one({"tenant_id": "hotel", "id": "fund", "booking_id": "b", "currency": "USD", "method": "card", "business_date": DAY})
    await db.security_fund_operations.insert_one({"_id": "received", "tenant_id": "hotel", "fund_id": "fund", "booking_id": "b", "currency": "USD", "action": "received", "amount_minor": 2000, "business_date": DAY})
    p = await v.preview_daily_valuation(db, "hotel", "run", RATES)
    await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator")
    next_day = "2026-10-02"
    await db.night_audit_runs.insert_one({"tenant_id": "hotel", "id": "next", "business_date": next_day, "status": "completed"})
    await db.security_fund_operations.insert_one({"_id": "apply", "tenant_id": "hotel", "fund_id": "fund", "booking_id": "b", "currency": "USD", "action": "apply", "amount_minor": 2000, "business_date": next_day})
    rates = {**RATES, "business_date": next_day}
    p = await v.preview_daily_valuation(db, "hotel", "next", rates)
    assert p["payment_total_try"] == 0
    assert p["lines"] == [
        {"account_code": "340", "debit": 1000, "memo": "İade edilebilir güvence yükümlülüğü", "currency": "USD", "foreign_amount": 20, "exchange_rate": "50"},
        {"account_code": "120", "credit": 1000, "memo": "Güvence apply; satış geliri değildir", "currency": "USD", "foreign_amount": 20, "exchange_rate": "50"}]
    with pytest.raises(v.OperationalValuationError, match="realised FX"):
        await v.preview_daily_valuation(db, "hotel", "next", {**rates, "rates_to_try": {"USD": "51", "EUR": "55"}})


async def seed(db, *, original=True):
    await db.gl_operational_mappings.insert_one({"tenant_id": "hotel", **MAPPING})
    await db.gl_accounts.insert_many([{"tenant_id": "hotel", "code": code, "active": True, "name": code} for code in ("100", "108", "102", "120", "600", "391", "340")])
    await db.night_audit_runs.insert_one({"tenant_id": "hotel", "id": "run", "business_date": DAY, "status": "completed", "gl_bridge_status": "posted" if original else "failed"})
    await db.folio_charges.insert_many([
        {"tenant_id": "hotel", "id": "c", "folio_id": "f", "business_date": DAY, "date": "2026-10-24", "currency": "EUR", "total": 110, "tax_amount": 10},
        {"tenant_id": "other", "id": "x", "business_date": DAY, "currency": "EUR", "total": 9999, "tax_amount": 0},
        {"tenant_id": "hotel", "id": "internal", "business_date": DAY, "currency": "EUR", "total": 500, "category": "split_adjustment"},
    ])
    await db.payments.insert_many([
        {"tenant_id": "hotel", "id": "p", "business_date": DAY, "currency": "EUR", "amount": 110, "method": "cash"},
        {"tenant_id": "hotel", "id": "not-cash", "business_date": DAY, "currency": "EUR", "amount": 999, "method": "city_ledger"},
    ])
    if original:
        old = await post_journal_entry(db, "hotel", date=DAY, memo="Preserved legacy nominal entry",
            lines=[{"account_code": "120", "debit": 110}, {"account_code": "600", "credit": 100}, {"account_code": "391", "credit": 10}],
            source="night_audit", source_ref="run", actor="old", idempotency_key="operational-daily:" + DAY)
        await db.night_audit_runs.update_one({"tenant_id": "hotel", "id": "run"}, {"$set": {"gl_journal_entry_id": old["id"]}})
        return old


async def test_real_mongo_single_atomic_correction_replay_conservation_and_sealed_manifest(ledger_db, monkeypatch):
    db = ledger_db
    old = await seed(db)
    before = deepcopy(old)
    p = await v.preview_daily_valuation(db, "hotel", "run", RATES)
    assert p["action"] == "correct" and p["charge_total_try"] == p["payment_total_try"] == 6050
    assert await db.gl_journal_entries.count_documents({}) == 1  # preview is read-only
    result = await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator")
    assert result["status"] == "corrected"
    replay = await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator")
    assert replay["status"] == "already_corrected" and replay["entry_id"] == result["entry_id"]
    assert await db.gl_journal_entries.count_documents({}) == 2
    assert await db.gl_journal_entries.find_one({"id": old["id"]}, {"_id": 0}) == before
    correction = await db.gl_journal_entries.find_one({"id": result["entry_id"]}, {"_id": 0})
    assert verify_journal_entry_hash(correction)
    corrupted = deepcopy(correction)
    corrupted["source_manifest"]["valuation"]["rates_to_try"]["EUR"] = "1"
    assert not verify_journal_entry_hash(corrupted)
    from domains.accounting import gl_router
    monkeypatch.setattr(gl_router, "db", db)
    report = await gl_router.operational_reconciliation(DAY, SimpleNamespace(tenant_id="hotel", role="admin"))
    assert report["folios"]["source_valuation_verified"], report
    assert report["folios"]["payment_total"] == report["folios"]["gl_total"] == 6050
    assert report["folios"]["variance"] == 0 and report["healthy"]
    await db.folio_charges.update_one({"tenant_id": "hotel", "id": "c"}, {"$set": {"total": 111}})
    report = await gl_router.operational_reconciliation(DAY, SimpleNamespace(tenant_id="hotel", role="admin"))
    assert not report["healthy"] and not report["folios"]["source_valuation_verified"]


async def test_changed_preview_or_closed_period_never_posts_partial_reversal(ledger_db):
    db = ledger_db
    await seed(db)
    p = await v.preview_daily_valuation(db, "hotel", "run", RATES)
    await db.payments.update_one({"id": "p"}, {"$set": {"amount": 100}})
    with pytest.raises(v.OperationalValuationError, match="Preview changed"):
        await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator")
    assert await db.gl_journal_entries.count_documents({}) == 1
    p = await v.preview_daily_valuation(db, "hotel", "run", RATES)
    await db.gl_periods.update_many({"tenant_id": "hotel", "period_no": 10}, {"$set": {"status": "closed"}})
    with pytest.raises(GLPostingError):
        await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator")
    assert await db.gl_journal_entries.count_documents({}) == 1


async def test_missing_sources_never_erase_nonzero_original_journal(ledger_db):
    original = await seed(ledger_db)
    await ledger_db.folio_charges.delete_many({"tenant_id": "hotel"})
    await ledger_db.payments.delete_many({"tenant_id": "hotel"})
    for operation in (lambda: v.preview_daily_valuation(ledger_db, "hotel", "run", RATES),
                      lambda: v.post_daily_valuation(ledger_db, "hotel", "run", RATES, "stale-hash", "operator")):
        with pytest.raises(v.OperationalValuationError, match="Source history missing"):
            await operation()
    assert await ledger_db.gl_journal_entries.count_documents({}) == 1
    assert await ledger_db.gl_journal_entries.find_one({"id": original["id"]}, {"_id": 0}) == original


@pytest.mark.parametrize("corruption", [None, "hash", "source_ref", "source", "date"])
async def test_existing_empty_source_contra_is_visible_but_never_certifies_missing_history(ledger_db, monkeypatch, corruption):
    from domains.accounting import gl_router

    db = ledger_db
    await seed(db, original=False)
    await db.folio_charges.delete_many({"tenant_id": "hotel"})
    await db.payments.delete_many({"tenant_id": "hotel"})
    original = await post_journal_entry(db, "hotel", date=DAY, memo="Legacy receipt",
        lines=[{"account_code": "100", "debit": 8000}, {"account_code": "120", "credit": 8000}],
        source="night_audit", source_ref="run", actor="old", idempotency_key="operational-daily:" + DAY)
    manifest = plan()["manifest"]
    # Simulate an already posted pre-guard empty-source correction. Current
    # posting must keep rejecting this; only the read-only report is repaired.
    correction = await post_journal_entry(db, "hotel", date=DAY, memo="Legacy empty-source contra",
        lines=[{"account_code": "100", "credit": 8000}, {"account_code": "120", "debit": 8000}],
        source="night_audit_correction", source_ref="run", actor="old", source_manifest=manifest,
        idempotency_key="operational-correction:run")
    await db.night_audit_runs.update_one({"id": "run"}, {"$set": {
        "gl_bridge_status": "posted", "gl_journal_entry_id": original["id"], "gl_valued_entry_id": correction["id"]}})
    if corruption:
        # Re-seal wrong links so the test exercises link checks, not only hash.
        changed = {"hash": {"entry_hash": "bad"}, "source_ref": {"source_ref": "other-run"},
            "source": {"source": "night_audit"}, "date": {"date": "2026-10-02"}}[corruption]
        if corruption != "hash":
            from shared_kernel.gl_posting import compute_journal_entry_hash
            changed["entry_hash"] = compute_journal_entry_hash({**correction, **changed})
        await db.gl_journal_entries.update_one({"id": correction["id"]}, {"$set": changed})
    before = await db.gl_journal_entries.find({}, {"_id": 0}).to_list(10)
    monkeypatch.setattr(gl_router, "db", db)
    report = await gl_router.operational_reconciliation(DAY, SimpleNamespace(tenant_id="hotel", role="admin"))
    assert not report["healthy"] and not report["folios"]["source_valuation_verified"]
    assert any(b["code"] in {"source_valuation_invalid", "folio_gl_variance"} for b in report["blockers"])
    assert report["folios"]["payment_total"] == 0
    if corruption is None:
        assert report["folios"]["gl_total"] == report["folios"]["variance"] == 0
        assert report["journal"]["linked_entry_count"] == 2
        assert [b["code"] for b in report["blockers"]] == ["source_valuation_invalid"]
    else:
        assert report["folios"]["gl_total"] == 8000
        assert report["journal"]["linked_entry_count"] == 1
    assert await db.gl_journal_entries.find({}, {"_id": 0}).to_list(10) == before
    expected_error = "Multiple original source journals" if corruption == "source" else "Source history missing"
    with pytest.raises(v.OperationalValuationError, match=expected_error):
        await v.preview_daily_valuation(db, "hotel", "run", RATES)


async def test_genuine_empty_day_without_prior_money_is_still_no_activity(ledger_db):
    await seed(ledger_db, original=False)
    await ledger_db.folio_charges.delete_many({"tenant_id": "hotel"})
    await ledger_db.payments.delete_many({"tenant_id": "hotel"})
    preview = await v.preview_daily_valuation(ledger_db, "hotel", "run", RATES)
    assert preview["action"] == "no_activity" and preview["lines"] == []


async def test_committed_correction_response_failure_recovers_link_without_double_post(ledger_db, monkeypatch):
    db = ledger_db
    await seed(db)
    p = await v.preview_daily_valuation(db, "hotel", "run", RATES)
    collection = db.night_audit_runs
    wrapped = SimpleNamespace(**{name: db[name] for name in ("gl_operational_mappings", "gl_accounts", "gl_periods", "folio_charges", "extra_charges", "payments", "security_fund_operations", "security_funds", "gl_journal_entries", "gl_counters", "gl_sequence_reservations")},
        night_audit_runs=SimpleNamespace(find_one=collection.find_one, update_one=AsyncMock(side_effect=RuntimeError("response failure"))))
    with pytest.raises(RuntimeError):
        await v.post_daily_valuation(wrapped, "hotel", "run", RATES, p["preview_hash"], "operator")
    assert await db.gl_journal_entries.count_documents({}) == 2
    result = await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator")
    assert result["status"] == "already_corrected"
    assert await db.gl_journal_entries.count_documents({}) == 2


async def test_no_original_posts_once_and_other_tenant_cannot_access_run(ledger_db):
    db = ledger_db
    await seed(db, original=False)
    with pytest.raises(v.OperationalValuationError, match="not found"):
        await v.preview_daily_valuation(db, "other", "run", RATES)
    p = await v.preview_daily_valuation(db, "hotel", "run", RATES)
    assert p["action"] == "post"
    result = await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator")
    assert result["status"] == "posted"
    assert (await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator"))["status"] == "already_posted"
    assert await db.gl_journal_entries.count_documents({}) == 1


async def test_routes_enforce_accounting_role(ledger_db, monkeypatch):
    from domains.accounting import gl_router as gl
    monkeypatch.setattr(gl, "db", ledger_db)
    with pytest.raises(HTTPException) as error:
        await gl.preview_operational_valuation("run", gl.OperationalValuationIn(**RATES), SimpleNamespace(tenant_id="hotel", role="reception"))
    assert error.value.status_code == 403


async def test_concurrent_identical_corrections_do_not_duplicate_money(ledger_db):
    db = ledger_db
    await seed(db)
    p = await v.preview_daily_valuation(db, "hotel", "run", RATES)
    results = await asyncio.gather(*[v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator") for _ in range(2)], return_exceptions=True)
    assert any(isinstance(r, dict) for r in results)
    assert await db.gl_journal_entries.count_documents({}) == 2
    assert (await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator"))["status"] == "already_corrected"


async def test_concurrent_different_rates_cannot_adopt_another_payloads_journal(ledger_db):
    db = ledger_db
    await seed(db)
    second = {**RATES, "rates_to_try": {"EUR": "56"}}
    p1, p2 = [await v.preview_daily_valuation(db, "hotel", "run", r) for r in (RATES, second)]
    results = await asyncio.gather(v.post_daily_valuation(db, "hotel", "run", RATES, p1["preview_hash"], "operator"),
        v.post_daily_valuation(db, "hotel", "run", second, p2["preview_hash"], "operator"), return_exceptions=True)
    assert len([r for r in results if isinstance(r, dict)]) == 1
    assert await db.gl_journal_entries.count_documents({}) == 2


async def test_mapping_omission_preserves_new_accounts_and_rejects_asset_as_liability(ledger_db, monkeypatch):
    from domains.accounting import gl_router as gl
    await seed(ledger_db)
    await ledger_db.gl_operational_mappings.update_one({"tenant_id": "hotel"}, {"$set": {"created_at": "2026-01-01"}})
    monkeypatch.setattr(gl, "db", ledger_db)
    # The original mapping fixture's 340 must be a real liability account.
    await ledger_db.gl_accounts.update_one({"tenant_id": "hotel", "code": "340"}, {"$set": {"type": "liability"}})
    user = SimpleNamespace(tenant_id="hotel", role="finance", id="finance")
    result = await gl.update_operational_gl_mapping(gl.OperationalMappingIn(enabled=True), user)
    assert result["mapping"]["security_deposit_account_code"] == "340"
    with pytest.raises(HTTPException):
        await gl.update_operational_gl_mapping(gl.OperationalMappingIn(security_deposit_account_code="100"), user)


@pytest.mark.parametrize("code,method", [("USD", "cash"), ("TRY", "gift_card")])
async def test_direct_pos_never_assumes_foreign_base_is_try_or_unknown_method_is_bank(ledger_db, code, method):
    await seed(ledger_db, original=False)
    with pytest.raises(OperationalGLBridgeError):
        await post_direct_pos_to_gl(ledger_db, "hotel", transaction={"id": "txn", "order_id": "order", "transaction_date": DAY,
            "total_amount": 110, "tax_amount": 10, "currency": code, "payment_method": method}, order={}, posted_to_folio=False, actor="cashier")
    assert await ledger_db.gl_journal_entries.count_documents({}) == 0


async def test_reversed_correction_cannot_be_certified_and_keeps_foreign_positions(ledger_db, monkeypatch):
    from core import audit_chain, database
    from domains.accounting import gl_router as gl
    db = ledger_db
    await seed(db)
    p = await v.preview_daily_valuation(db, "hotel", "run", RATES)
    result = await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator")
    monkeypatch.setattr(gl, "db", db)
    # The reversal now commits its journal, source marker and audit chain in
    # one transaction. Every collection must use the isolated fixture's client,
    # not the application's independently constructed global Mongo client.
    monkeypatch.setattr(database, "client", db.client)
    monkeypatch.setattr(audit_chain, "_system_db", lambda: db)
    user = SimpleNamespace(tenant_id="hotel", role="finance", id="finance")
    reversal_request = gl.JournalReversalIn(date=DAY, reason="Source correction reversal acceptance", idempotency_key="reverse-correction-acceptance")
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as blocked:
        await gl.reverse_journal(result["entry_id"], reversal_request, user)
    assert blocked.value.status_code == 409
    assert await db.gl_journal_entries.count_documents({"reversal_of_entry_id": result["entry_id"]}) == 0
    # Emulate a legacy reversal made before the source guard existed. Keep the
    # reconciliation regression: an already-reversed historical correction must
    # never be certified, even though new independent reversals are blocked.
    monkeypatch.setattr(gl, "_journal_reversal_blocker", lambda entry, allocated: None)
    reversal = await gl.reverse_journal(result["entry_id"], reversal_request, user)
    assert any(r.get("currency") == "EUR" for r in reversal["entry"]["lines"])
    assert verify_journal_entry_hash(reversal["entry"])
    corrected = await db.gl_journal_entries.find_one({"id": result["entry_id"]})
    assert corrected["reversed_by_entry_id"] == reversal["entry"]["id"]
    audit = await db.audit_logs.find_one({"tenant_id": "hotel", "action": "gl_journal_reversed"})
    assert audit["record_hash"] == audit_chain.compute_record_hash(audit, audit["seq"], audit["prev_hash"])
    with pytest.raises(v.OperationalValuationError, match="manual reconciliation"):
        await v.preview_daily_valuation(db, "hotel", "run", RATES)


async def test_linked_legacy_original_without_daily_key_is_corrected_not_double_posted(ledger_db):
    db = ledger_db
    await seed(db, original=False)
    old = await post_journal_entry(db, "hotel", date=DAY, memo="Legacy source without daily key", lines=[
        {"account_code": "120", "debit": 110}, {"account_code": "600", "credit": 110}], source="night_audit", source_ref="run")
    await db.night_audit_runs.update_one({"id": "run"}, {"$set": {"gl_journal_entry_id": old["id"]}})
    p = await v.preview_daily_valuation(db, "hotel", "run", RATES)
    assert p["action"] == "correct" and p["original_entry_id"] == old["id"]
    await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "operator")
    assert await db.gl_journal_entries.count_documents({"source": "night_audit"}) == 1


async def test_ambiguous_duplicate_source_journals_fail_closed(ledger_db):
    db = ledger_db
    await seed(db)
    await post_journal_entry(db, "hotel", date=DAY, memo="Duplicate legacy source", lines=[
        {"account_code": "120", "debit": 110}, {"account_code": "600", "credit": 110}], source="night_audit", source_ref="run")
    with pytest.raises(v.OperationalValuationError, match="Multiple original"):
        await v.preview_daily_valuation(db, "hotel", "run", RATES)
    assert await db.gl_journal_entries.count_documents({}) == 2


def test_non_cash_adjustment_has_no_cash_or_tax_lines_and_supports_signed_rate_corrections():
    rows = [{"id": "comp", "currency": "TRY", "amount": 8400, "method": "discount", "payment_type": "comp_adjustment"},
            {"id": "correction", "currency": "EUR", "amount": -10, "method": "discount", "payment_type": "rate_correction"}]
    with pytest.raises(v.OperationalValuationError, match="sales-adjustment account"):
        plan(payments=rows)
    p = v.build_plan([], rows, {**MAPPING, "adjustment_account_code": "611"}, v.normalized_valuation(DAY, RATES))
    assert p["adjustment_total_try"] == 7850 and p["payment_total_try"] == 0
    assert p["payment_by_account_minor"] == {} and p["charge_total_try"] == 0
    assert {r["account_code"] for r in p["lines"]} == {"611", "120"}
    assert {r["kind"] for r in p["manifest"]["sources"]} == {"adjustment"}
    assert p["manifest"]["mapping"]["adjustment_account_code"] == "611"
    _, debit, credit = normalize_journal_lines(p["lines"])
    assert debit == credit == 8950
    with pytest.raises(v.OperationalValuationError, match="adjustment type"):
        v.build_plan([], [{**rows[0], "payment_type": "unknown"}], {**MAPPING, "adjustment_account_code": "611"}, v.normalized_valuation(DAY, RATES))
    with pytest.raises(v.OperationalValuationError, match="separate contra-sales"):
        v.build_plan([], rows, {**MAPPING, "adjustment_account_code": "100"}, v.normalized_valuation(DAY, RATES))


def test_optional_new_mapping_does_not_change_sealed_days_without_adjustments():
    charges = [{"id": "room", "currency": "EUR", "total": 110, "tax_amount": 10}]
    old = v.build_plan(charges, [], {k: value for k, value in MAPPING.items() if k != "adjustment_account_code"}, v.normalized_valuation(DAY, RATES))
    new = v.build_plan(charges, [], {**MAPPING, "adjustment_account_code": "611"}, v.normalized_valuation(DAY, RATES))
    assert old["manifest"] == new["manifest"] and old["lines"] == new["lines"]


async def test_real_mongo_adjustment_is_source_bound_deduplicated_replay_safe_and_reconciles(ledger_db, monkeypatch):
    from domains.accounting import gl_router as gl
    db = ledger_db
    old = await seed(db)
    await db.gl_accounts.insert_one({"tenant_id": "hotel", "code": "611", "active": True, "type": "revenue", "normal_balance": "debit"})
    await db.gl_operational_mappings.update_one({"tenant_id": "hotel"}, {"$set": {"adjustment_account_code": "611"}})
    adjustment = {"tenant_id": "hotel", "id": "comp", "booking_id": "b", "folio_id": "f", "business_date": DAY,
                  "amount": 10, "currency": "EUR", "method": "discount", "payment_type": "comp_adjustment", "idempotency_key": "same-comp"}
    await db.payments.insert_many([adjustment, {**adjustment, "id": "retry"},
        {**adjustment, "id": "pending", "idempotency_key": "pending", "status": "pending"},
        {**adjustment, "id": "other", "tenant_id": "other"}])
    p = await v.preview_daily_valuation(db, "hotel", "run", RATES)
    assert p["adjustment_total_try"] == 550 and p["payment_total_try"] == 6050
    assert sum(r["kind"] == "adjustment" for r in p["manifest"]["sources"]) == 1
    result = await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "finance")
    replay = await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "finance")
    assert result["entry_id"] == replay["entry_id"] and replay["status"] == "already_corrected"
    assert await db.gl_journal_entries.find_one({"id": old["id"]}, {"_id": 0}) == old
    monkeypatch.setattr(gl, "db", db)
    report = await gl.operational_reconciliation(DAY, SimpleNamespace(tenant_id="hotel", role="finance"))
    assert report["healthy"] and report["folios"]["non_cash_adjustments_try"] == 550
    assert report["folios"]["payment_total"] == report["folios"]["gl_total"] == 6050
    await db.payments.update_many({"tenant_id": "hotel", "idempotency_key": "same-comp"}, {"$set": {"amount": 11}})
    report = await gl.operational_reconciliation(DAY, SimpleNamespace(tenant_id="hotel", role="finance"))
    assert not report["healthy"] and any(b["code"] == "non_cash_adjustments_unposted" for b in report["blockers"])


async def test_real_mongo_discount_only_day_is_not_falsely_healthy_when_unposted(ledger_db, monkeypatch):
    from domains.accounting import gl_router as gl
    db = ledger_db
    await db.gl_operational_mappings.insert_one({"tenant_id": "hotel", **MAPPING})
    await db.payments.insert_one({"tenant_id": "hotel", "id": "comp", "business_date": DAY,
        "amount": 100, "currency": "TRY", "method": "discount", "payment_type": "comp_adjustment"})
    monkeypatch.setattr(gl, "db", db)
    report = await gl.operational_reconciliation(DAY, SimpleNamespace(tenant_id="hotel", role="finance"))
    assert not report["healthy"] and report["folios"]["payment_total"] == 0
    assert report["folios"]["non_cash_adjustments_by_currency"] == {"TRY": 100}
    assert report["folios"]["non_cash_adjustments_try"] is None
    await db.gl_accounts.insert_many([
        {"tenant_id": "hotel", "code": "120", "active": True},
        {"tenant_id": "hotel", "code": "611", "active": True}])
    await db.gl_operational_mappings.update_one({"tenant_id": "hotel"}, {"$set": {"adjustment_account_code": "611"}})
    await db.night_audit_runs.insert_one({"tenant_id": "hotel", "id": "run", "business_date": DAY, "status": "completed"})
    p = await v.preview_daily_valuation(db, "hotel", "run", RATES)
    assert p["action"] == "post" and p["payment_total_try"] == p["charge_total_try"] == 0
    await v.post_daily_valuation(db, "hotel", "run", RATES, p["preview_hash"], "u")
    report = await gl.operational_reconciliation(DAY, SimpleNamespace(tenant_id="hotel", role="finance"))
    assert report["healthy"] and report["folios"]["payment_total"] == report["folios"]["gl_total"] == 0
    assert report["folios"]["non_cash_adjustments_try"] == 100


@pytest.mark.parametrize("code,type_,normal", [("100", "asset", "debit"), ("611", "revenue", "credit"), ("600", "revenue", "debit")])
async def test_adjustment_mapping_rejects_cash_normal_revenue_or_reused_accounts(ledger_db, monkeypatch, code, type_, normal):
    from domains.accounting import gl_router as gl
    db = ledger_db
    await seed(db)
    await db.gl_accounts.update_one({"tenant_id": "hotel", "code": "340"}, {"$set": {"type": "liability", "normal_balance": "credit"}})
    await db.gl_accounts.update_one({"tenant_id": "hotel", "code": code},
        {"$set": {"active": True, "type": type_, "normal_balance": normal}}, upsert=True)
    monkeypatch.setattr(gl, "db", db)
    with pytest.raises(HTTPException) as exc:
        await gl.update_operational_gl_mapping(gl.OperationalMappingIn(adjustment_account_code=code), SimpleNamespace(tenant_id="hotel", role="finance", id="u"))
    assert exc.value.status_code == 409
    assert "İkram/indirim" in exc.value.detail


async def test_adjustment_mapping_accepts_separate_contra_sales_account_and_logs_it(ledger_db, monkeypatch):
    from domains.accounting import gl_router as gl
    db = ledger_db
    await seed(db)
    await db.gl_accounts.update_one({"tenant_id": "hotel", "code": "340"}, {"$set": {"type": "liability", "normal_balance": "credit"}})
    await db.gl_accounts.insert_one({"tenant_id": "hotel", "code": "611", "active": True, "type": "revenue", "normal_balance": "debit"})
    monkeypatch.setattr(gl, "db", db)
    monkeypatch.setattr(gl, "log_audit_event", AsyncMock())
    result = await gl.update_operational_gl_mapping(gl.OperationalMappingIn(adjustment_account_code="611"), SimpleNamespace(tenant_id="hotel", role="finance", id="u"))
    assert result["mapping"]["adjustment_account_code"] == "611" and result["mapping"]["enabled"]
    assert gl.log_audit_event.await_args.kwargs["after_value"]["adjustment_account_code"] == "611"


@pytest.mark.parametrize("direction", [1, -1])
def test_complete_explicit_breakdown_does_not_require_redundant_aggregate(direction):
    source = {"id": "legacy", "currency": "TRY", "total": 112 * direction,
              "tax_breakdown": {"vat": 10 * direction, "accommodation_tax": 2 * direction}}
    original = deepcopy(source)
    result = v.source_tax_components(source)
    assert result == (1200 * direction, 200 * direction)
    assert source == original
    assert result == v.source_tax_components({**source, "tax_amount": 12 * direction})


@pytest.mark.parametrize("breakdown", [{}, {"vat": 10}, {"accommodation_tax": 2},
                                      {"vat": None, "accommodation_tax": 2}])
def test_partial_tax_evidence_stays_blocked_with_actionable_source_context(breakdown):
    source = {"id": "legacy", "folio_id": "folio", "description": "Service",
              "currency": "TRY", "total": 112, "tax_breakdown": breakdown}
    with pytest.raises(v.OperationalValuationError, match="Unknown source tax") as failure:
        v.source_tax_components(source)
    assert '"folio_id": "folio"' in str(failure.value)
    assert '"total": 112' in str(failure.value)


def test_complete_breakdown_cannot_hide_conflicting_vat_or_invalid_signed_tax():
    source = {"id": "legacy", "total": 112, "tax_breakdown": {"vat": 10, "accommodation_tax": 2}}
    for change in ({"vat_amount": 9}, {"total": 11},
                   {"tax_breakdown": {"vat": -1, "accommodation_tax": 2}}):
        with pytest.raises(v.OperationalValuationError):
            v.source_tax_components({**source, **change})


@pytest.mark.asyncio
async def test_linked_laundry_ledger_tax_is_bound_without_rewriting_charge():
    charge = {"id": "charge", "source_laundry_order_id": "wash", "source_ledger_entry_id": "ledger",
              "booking_id": "stay", "folio_id": "folio", "currency": "TRY", "business_date": DAY, "total": 150}
    ledger = {"id": "ledger", "tenant_id": "hotel", "booking_id": "stay", "folio_id": "folio", "currency": "TRY",
              "business_date": DAY, "entry_type": "charge", "idempotency_key": "laundry:wash", "amount": 150, "tax_amount": 0}
    db = SimpleNamespace(folio_ledger=SimpleNamespace(find_one=AsyncMock(return_value=ledger)))
    original = deepcopy(charge)
    resolved = (await v.resolve_laundry_tax_evidence(db, "hotel", [charge]))[0]
    assert charge == original and "tax_amount" not in charge
    assert resolved["tax_amount"] == 0
    assert plan([resolved])["manifest"]["sources"][0]["tax_evidence"]["id"] == "ledger"
    db.folio_ledger.find_one.assert_awaited_with({"tenant_id": "hotel", "id": "ledger"}, {"_id": 0})
    for change in ({"tax_amount": None}, {"is_voided": True}, {"currency": "USD"}, {"business_date": "2026-09-30"},
                   {"folio_id": "other"}, {"booking_id": "other"}, {"amount": 149}, {"idempotency_key": "other"}):
        db.folio_ledger.find_one.return_value = {**ledger, **change}
        assert await v.resolve_laundry_tax_evidence(db, "hotel", [charge]) == [charge]


def test_tax_preflight_reports_all_missing_sources_before_building_any_journal():
    import json
    charges = [{"id": "parking", "currency": "TRY", "total": 150}, {"id": "transfer", "currency": "TRY", "total": 850}]
    with pytest.raises(v.OperationalValuationError) as failure:
        plan(charges)
    rows = json.loads(str(failure.value).split(': ', 1)[1])
    assert [row['id'] for row in rows] == ['parking', 'transfer']
    assert [row['total'] for row in rows] == [150, 850]


@pytest.mark.parametrize("posted_by,tax_amount", [("night_audit", 0), ("operator", 10)])
def test_ambiguous_aggregate_tax_identifies_source_without_changing_or_leaking_it(posted_by, tax_amount):
    source = {"id": "ambiguous-charge", "booking_id": "stay", "folio_id": "folio",
              "charge_category": "laundry", "currency": "TRY", "total": 120,
              "tax_amount": tax_amount, "vat_amount": 10, "posted_by": posted_by,
              "guest_email": "private@example.com", "token": "must-not-leak"}
    before = deepcopy(source)
    with pytest.raises(v.OperationalValuationError, match="Aggregate room tax") as failure:
        v.source_tax_components(source)
    message = str(failure.value)
    assert '"id": "ambiguous-charge"' in message
    assert '"folio_id": "folio"' in message
    assert '"charge_category": "laundry"' in message
    assert "private@example.com" not in message and "must-not-leak" not in message
    assert source == before


@pytest.mark.asyncio
@pytest.mark.parametrize("existing_vat", [None, 25])
async def test_linked_laundry_vat_is_not_misread_as_additional_tax(existing_vat):
    charge = {"id": "wash-charge", "source_laundry_order_id": "wash", "source_ledger_entry_id": "ledger",
              "booking_id": "stay", "folio_id": "folio", "currency": "TRY", "business_date": DAY,
              "charge_category": "laundry", "total": 150, "vat_amount": existing_vat}
    ledger = {"id": "ledger", "tenant_id": "hotel", "booking_id": "stay", "folio_id": "folio",
              "currency": "TRY", "business_date": DAY, "entry_type": "charge",
              "idempotency_key": "laundry:wash", "amount": 150, "tax_amount": 25}
    db = SimpleNamespace(folio_ledger=SimpleNamespace(find_one=AsyncMock(return_value=ledger)))
    before = deepcopy(charge)
    resolved = (await v.resolve_laundry_tax_evidence(db, "hotel", [charge]))[0]
    assert v.source_tax_components(resolved) == (2500, 0)
    assert resolved["tax_amount"] == 0 and resolved["vat_amount"] == 25
    assert charge == before and ledger["tax_amount"] == 25
    conflicting = {**charge, "vat_amount": 24}
    assert await v.resolve_laundry_tax_evidence(db, "hotel", [conflicting]) == [conflicting]


def test_legacy_inclusive_laundry_snapshot_matches_revenue_without_mutating_source():
    source = {"id": "legacy-wash", "charge_category": "laundry", "currency": "TRY",
              "total": 150, "net_amount": 125, "vat_amount": 25, "tax_amount": 25,
              "tax_inclusive": True, "tax_snapshot": {"status": "verified"}}
    original = deepcopy(source)
    assert v.source_tax_components(source) == (2500, 0)
    assert source == original
    journal = plan([source])
    assert journal["charge_total_try"] == 150
    assert sum(row["credit"] for row in journal["lines"] if row["account_code"] == MAPPING["tax_account_code"]) == 25
    assert normalize_journal_lines(journal["lines"])[1:] == (150, 150)
    assert source == original
    assert v.source_tax_components({**source, "tax_amount": 0}) == (2500, 0)
    for change in ({"net_amount": 124}, {"tax_inclusive": False},
                   {"tax_snapshot": {"status": "missing"}}, {"charge_category": "room"},
                   {"tax_amount": 24}, {"posted_by": "night_audit"},
                   {"tax_breakdown": {"vat": 24, "accommodation_tax": 1}}):
        with pytest.raises(v.OperationalValuationError):
            v.source_tax_components({**source, **change})


def test_aggregate_diagnostic_does_not_expose_posting_actor_email():
    source = {"id": "legacy", "total": 150, "tax_amount": 25, "vat_amount": 25,
              "posted_by": "operator-private@example.com"}
    with pytest.raises(v.OperationalValuationError) as failure:
        v.source_tax_components(source)
    assert "operator-private@example.com" not in str(failure.value)


@pytest.mark.parametrize('missing_date', [None, ''])
@pytest.mark.parametrize('refund', [False, True])
def test_native_try_identity_receipt_does_not_need_an_fx_date(missing_date, refund):
    payment = {'id': 'native-try', 'booking_id': 'stay', 'folio_id': 'folio',
        'business_date': DAY, 'currency': 'TRY', 'amount': 25, 'method': 'cash',
        'received_currency': 'TRY', 'received_amount': 25, 'exchange_rate': 1,
        'reporting_currency': 'TRY', 'reporting_amount': 25, 'exchange_rate_date': missing_date,
        'payment_type': 'refund' if refund else 'interim'}
    before = deepcopy(payment)
    result = plan(payments=[payment])
    assert result['payment_total_try'] == (-25 if refund else 25)
    assert normalize_journal_lines(result['lines'])[1:] == (25, 25)
    assert result['manifest']['sources'][0]['receipt_binding']['kind'] == 'native_try_identity'
    assert payment == before
    for change in ({'currency': 'USD'}, {'received_currency': 'USD'}, {'business_date': '2026-10-02'},
                   {'reporting_currency': 'USD'}, {'received_amount': 24}, {'reporting_amount': 24},
                   {'exchange_rate': 2}, {'exchange_rate_date': '2026-10-02'}):
        with pytest.raises(v.OperationalValuationError):
            plan(payments=[{**payment, **change}])


def test_unbound_fx_receipt_error_identifies_only_safe_source_fields():
    payment = {'id': 'unbound-fx', 'booking_id': 'stay', 'currency': 'USD', 'amount': 20,
        'method': 'card', 'reporting_currency': 'TRY', 'reporting_amount': 1000,
        'business_date': DAY, 'exchange_rate_date': None, 'guest_email': 'private@example.com',
        'token': 'must-not-leak'}
    with pytest.raises(v.OperationalValuationError, match='source day') as failure:
        plan(payments=[payment])
    assert '"id": "unbound-fx"' in str(failure.value)
    assert 'private@example.com' not in str(failure.value) and 'must-not-leak' not in str(failure.value)

@pytest.mark.asyncio
async def test_daily_sources_includes_manual_extra_once_with_immutable_tax_and_quantity(ledger_db):
    source = {'tenant_id': 't', 'id': 'minibar', 'business_date': DAY,
              'charge_type': 'minibar', 'charge_amount': 60, 'quantity': 2,
              'currency': 'TRY', 'tax_amount': 0, 'vat_amount': 20,
              'tax_breakdown': {'vat': 20, 'accommodation_tax': 0}}
    await ledger_db.extra_charges.insert_many([
        deepcopy(source), {**source, 'id': 'void', 'voided': True},
        {**source, 'id': 'other-tenant', 'tenant_id': 'foreign'},
        {**source, 'id': 'tomorrow', 'business_date': '2026-10-02'},
        {**source, 'id': 'mirror'}, {**source, 'id': 'same-id'}])
    await ledger_db.folio_charges.insert_many([
        {**source, 'id': 'folio-mirror', 'source_extra_charge_id': 'mirror', 'total': 120},
        {**source, 'id': 'same-id', 'total': 120}])
    charges, payments, security = await v.daily_sources(ledger_db, 't', DAY)
    assert {r['id'] for r in charges} == {'minibar', 'folio-mirror', 'same-id'}
    assert plan(charges)['charge_total_try'] == 360
    original = await ledger_db.extra_charges.find_one({'id': 'minibar'}, {'_id': 0})
    assert original == source


async def test_failed_completed_close_blocks_reconciliation_even_without_collections(ledger_db, monkeypatch):
    from domains.accounting import gl_router as gl
    await ledger_db.gl_operational_mappings.insert_one({"tenant_id": "hotel", **MAPPING})
    run = {"tenant_id": "hotel", "id": "closed", "business_date": DAY, "status": "completed", "gl_bridge_status": "failed"}
    await ledger_db.night_audit_runs.insert_one(dict(run))
    monkeypatch.setattr(gl, "db", ledger_db)
    user = SimpleNamespace(tenant_id="hotel", role="finance")
    result = await gl.operational_reconciliation(DAY, user)
    assert not result["healthy"]
    assert any(b["code"] == "night_audit_unposted" and b["run_id"] == "closed" for b in result["blockers"])
    await ledger_db.night_audit_runs.update_one({"id": "closed"}, {"$set": {"gl_bridge_status": "no_activity"}})
    await ledger_db.night_audit_runs.insert_one({**run, "id": "superseded", "status": "rerun_superseded"})
    assert (await gl.operational_reconciliation(DAY, user))["healthy"]


async def test_open_day_golf_review_updates_four_gross_receivables_without_posting_again(ledger_db, monkeypatch):
    from core import audit_chain
    from core.integrations import department_tax_review as review
    db = ledger_db
    monkeypatch.setattr(audit_chain, "_system_db", lambda: db)
    scope = {"tenant_id": "hotel"}
    await db.tenant_settings.insert_one({**scope, "business_date": DAY})
    from domains.golf import router as golf
    monkeypatch.setattr(golf, "get_system_db", lambda: db)
    await db.golf_courses.insert_one({**scope, "id": "course", "currency": "TRY"})
    finance = SimpleNamespace(**scope, id="finance")
    tariff = {"valid_from": DAY, "currency": "TRY", "green_vat_rate": 20, "cart_vat_rate": 20,
              "reference": "Commercial golf demo tariff"}
    first_tariff = await golf.add_golf_tariff("course", golf.GolfTaxTariff(**tariff), finance)
    repeat = golf.GolfTaxTariff(**{**tariff, "green_vat_rate": "20.0", "cart_vat_rate": "20.00"})
    assert (await golf.add_golf_tariff("course", repeat, finance))["id"] == first_tariff["id"]
    assert await db.golf_tax_tariffs.count_documents(scope) == 1
    accounts = []
    for i in range(4):
        amount = 2400 if i == 0 else 1800
        accounts.append({"reservation_id": f"stay-{i}", "folio_id": f"folio-{i}", "player_id": str(i),
                         "green_fee": 1800, "cart_fee": 600, "cart_count": int(i == 0), "amount": amount})
        await db.folios.insert_one({**scope, "id": f"folio-{i}", "balance": amount})
        await db.folio_charges.insert_one({**scope, "id": str(i), "booking_id": f"stay-{i}", "folio_id": f"folio-{i}",
            "amount": amount, "total": amount, "currency": "TRY", "business_date": DAY, "charge_category": "golf",
            "source_golf_booking_id": f"tee:{i}"})
        await db.folio_postings.insert_one({**scope, "reference": "tee", "dedup_key": f"golf_module:tee:{i}", "posting_type": "CHARGE",
            "source": "golf_module", "folio_charge_id": str(i), "folio_id": f"folio-{i}", "reservation_id": f"stay-{i}",
            "currency": "TRY", "amount": amount})
    await db.golf_tee_bookings.insert_one({**scope, "id": "tee", "course_id": "course", "status": "completed",
                                          "currency": "TRY", "payer_accounts": accounts})
    run = f"open:{DAY}"
    for i in range(4):
        data = {"source_id": str(i), "reference": "Separate charges per documented golf tariff", "vat_rate": None}
        plan, _ = await review.preview(db, "hotel", run, data["source_id"], None, data["reference"])
        data["expected_preview_hash"] = plan["preview_hash"]
        first = await review.apply(db, "hotel", run, data, "finance")
        replay = await review.apply(db, "hotel", run, data, "finance")
        assert first["review_id"] == replay["review_id"] and replay["status"] == "already_applied"
    rows = await db.folio_charges.find(scope).to_list(None)
    assert len(rows) == 4 and sum(r["total"] for r in rows) == 7800
    assert sum(r["amount"] for r in rows) == 6500 and sum(r["vat_amount"] for r in rows) == 1300
    assert await db.gl_journal_entries.count_documents(scope) == 0
    assert await db.department_tax_reviews.count_documents(scope) == 4


@pytest.mark.parametrize("existing_invoice", [False, True])
async def test_independent_supplier_invoice_matches_receipts_and_posts_once(ledger_db, monkeypatch, existing_invoice):
    from domains.accounting import ap_router as ap
    from routers import procurement
    db = ledger_db
    monkeypatch.setattr(ap, "db", db)
    monkeypatch.setattr(procurement, "get_system_db", lambda: db)
    scope = {"tenant_id": "hotel"}
    user = SimpleNamespace(**scope, id="tester", username="tester", role="super_admin", is_super_admin=True)
    await db.proc_suppliers.insert_one({**scope, "id": "vendor", "name": "Synthetic supplier"})
    await db.proc_purchase_orders.insert_one({**scope, "id": "po", "supplier_id": "vendor", "currency": "TRY",
        "status": "received", "lines": [{"item_name": "Towel", "quantity": 10, "unit_cost": 100, "inventory_item_id": "towel"}],
        "subtotal": 1000, "tax_total": 100})
    for key, qty in (("first", 4), ("second", 6)):
        await db.proc_goods_receipts.insert_one({**scope, "id": key, "po_id": "po", "supplier_id": "vendor",
            "lines": [{"po_line_idx": 0, "qc_status": "accepted", "received_qty": qty}]})
    for code, kind in (("153", "asset"), ("191", "asset"), ("320", "liability")):
        await db.gl_accounts.insert_one({**scope, "code": code, "name": code, "active": True, "type": kind})
    await db.ap_gl_mapping.insert_one({**scope, "enabled": True})
    line = {"po_line_idx": 0, "quantity": 10, "unit_cost": 100}
    body = {"supplier_id": "vendor", "invoice_no": "SUP-123", "po_id": "po", "due_date": DAY, "issue_date": DAY, "subtotal": 1000, "tax": 100}
    for changes in ({"quantity": 9}, {"unit_cost": 101}):
        with pytest.raises(HTTPException) as failure:
            await ap.create_invoice(ap.InvoiceIn(**body, lines=[{**line, **changes}]), user)
        assert failure.value.status_code == 409
    assert await db.ap_invoices.count_documents(scope) == await db.gl_journal_entries.count_documents(scope) == 0
    if existing_invoice:
        await db.ap_invoices.insert_one({**scope, **body, "id": "legacy-invoice", "status": "open",
                                         "paid_amount": 0, "total_amount": 1100, "currency": "TRY"})
    result = (await ap.create_invoice(ap.InvoiceIn(**body, lines=[line]), user))["invoice"]
    if existing_invoice:
        assert result["id"] == "legacy-invoice"
    replay = (await ap.create_invoice(ap.InvoiceIn(**body, lines=[{**line, "unit_cost": "100.00"}]), user))["invoice"]
    assert replay["id"] == result["id"] and replay["gl_journal_entry_id"] == result["gl_journal_entry_id"]
    assert await db.ap_invoices.count_documents(scope) == 1
    assert result["three_way_match"]["receipt_ids"] == ["first", "second"] and result["gl_status"] == "posted"
    repeat = await procurement.post_invoice_to_gl(procurement.PurchaseOrderGLPostIn(purchase_order_id="po"), user, None)
    assert repeat["journal_entry_id"] == result["gl_journal_entry_id"]
    journal = await db.gl_journal_entries.find_one({**scope, "id": repeat["journal_entry_id"]})
    assert [(r["account_code"], r["debit"], r["credit"]) for r in journal["lines"]] == [
        ("153", 1000, 0), ("191", 100, 0), ("320", 0, 1100)]
    assert await db.gl_journal_entries.count_documents(scope) == 1


async def test_fnb_cost_uses_pos_business_day_batch_yield_and_scoped_stock(ledger_db, monkeypatch):
    from domains.pms import fnb_cost_router as fnb
    monkeypatch.setattr(fnb, "db", ledger_db)
    scope = {"tenant_id": "hotel"}
    finance = SimpleNamespace(**scope, id="fin", role="finance")
    await ledger_db.inventory_items.insert_one({**scope, "id": "flour", "unit": "kg", "unit_cost": 80})
    await ledger_db.pos_menu_items.insert_one({**scope, "id": "dish", "unit_price": 100})
    await ledger_db.fnb_recipes.insert_one({**scope, "menu_item_id": "dish", "yield_portions": 4,
        "ingredients": [{"inventory_item_id": "flour", "quantity": 2}]})
    line = {"item_id": "dish", "quantity": 3, "category": "food"}
    sale = {**scope, "outlet_id": "restaurant", "business_date": DAY, "created_at": "2026-12-02T16:00:00",
            "payment_status": "paid", "order_items": [line], "items": [line]}
    await ledger_db.pos_orders.insert_many([dict(sale), {**sale, "business_date": "2025-01-01"},
        {**sale, "payment_status": "unpaid"}, {**sale, "order_items": [{**line, "category": "retail"}]},
        {**scope, "outlet_id": "restaurant", "created_at": DAY + "T23:00:00", "items": [{"item_id": "dish", "quantity": 1}]}])
    movement = {**scope, "movement_type": "out", "product_id": "flour", "quantity": 2.2,
                "timestamp": DAY + "T23:55:00", "outlet_id": "restaurant"}
    await ledger_db.inventory_movements.insert_many([dict(movement), {**movement, "outlet_id": "bar"}])
    result = await fnb.recipe_cost("dish", finance)
    assert (result["cost_per_portion"], result["menu_price"], result["food_cost_pct"]) == (40, 100, 40)
    result = await fnb.yield_variance(DAY, DAY, "restaurant", finance)
    assert result["totals"]["matched_order_lines"] == 2
    row, = result["rows"]
    assert (row["theoretical_qty"], row["actual_qty"], row["theoretical_cost"], row["actual_cost"]) == (2, 2.2, 160, 176)
    await ledger_db.inventory_items.update_one(scope, {"$unset": {"unit_cost": ""}})
    assert (await fnb.recipe_cost("dish", finance))["food_cost_pct"] is None
    with pytest.raises(HTTPException) as error:
        await fnb.post_fnb_cost_to_gl(DAY, DAY, "restaurant", finance)
    assert error.value.status_code == 409
    assert await ledger_db.gl_journal_entries.count_documents(scope) == 0


async def test_kitchen_issue_uses_sale_day_outlet_and_historical_issue_cost(ledger_db, monkeypatch):
    from domains.pms import fnb_cost_router as fnb
    from routers.finance import accounting

    monkeypatch.setattr(fnb, "db", ledger_db)
    monkeypatch.setattr(accounting, "db", ledger_db)
    scope = {"tenant_id": "hotel"}
    user = SimpleNamespace(**scope, id="fin", role="finance", name="Finance")
    await ledger_db.inventory_items.insert_one({**scope, "id": "water", "name": "Water", "unit_cost": 20, "quantity": 52})
    await ledger_db.fnb_recipes.insert_one({**scope, "menu_item_id": "snack", "yield_portions": 4,
        "ingredients": [{"inventory_item_id": "water", "quantity": 4}]})
    order = {**scope, "outlet_id": "terrace", "business_date": DAY, "payment_status": "paid",
             "order_items": [{"item_id": "snack", "quantity": 1, "category": "food"}]}
    await ledger_db.pos_orders.insert_many([{**order, "id": "sale"}, {**order, "id": "other", "outlet_id": "bar"}])
    await accounting.create_stock_movement("water", "out", 1, 20, reference="sale", current_user=user, _perm=None)
    assert (await ledger_db.inventory_items.find_one(scope))["quantity"] == 51
    await ledger_db.stock_movements.insert_many([
        {**scope, "item_id": "water", "movement_type": "out", "quantity": 4, "unit_cost": 20, "reference": "other"},
        {**scope, "item_id": "water", "movement_type": "out", "quantity": 9, "unit_cost": 20, "reference": "housekeeping"},
        {"tenant_id": "different-hotel", "item_id": "water", "movement_type": "out", "quantity": 8, "unit_cost": 20, "reference": "sale"},
    ])
    await ledger_db.inventory_items.update_one(scope, {"$set": {"unit_cost": 25}})
    report = await fnb.yield_variance(DAY, DAY, "terrace", user)
    assert report["totals"]["theoretical_cost"] == 25 and report["totals"]["actual_cost"] == 20
    assert report["rows"][0]["actual_qty"] == 1
    await ledger_db.gl_accounts.insert_many([{**scope, "code": "740", "type": "expense", "active": True},
                                             {**scope, "code": "150", "type": "asset", "active": True}])
    with pytest.raises(HTTPException) as stale:
        await fnb.post_fnb_cost_to_gl(DAY, DAY, "terrace", user, expected_cost=25)
    assert stale.value.status_code == 409
    journal = await fnb.post_fnb_cost_to_gl(DAY, DAY, "terrace", user, expected_cost=20)
    assert journal == await fnb.post_fnb_cost_to_gl(DAY, DAY, "terrace", user)
    with pytest.raises(HTTPException) as overlap:
        await fnb.post_fnb_cost_to_gl(DAY, DAY, None, user)
    assert overlap.value.status_code == 409
    entry = await ledger_db.gl_journal_entries.find_one({**scope, "id": journal["journal_entry_id"]})
    assert entry["total_credit"] == entry["total_debit"] == 20 and verify_journal_entry_hash(entry)


async def test_package_gl_accounts_authorization_mapping_and_unique_day_entry(ledger_db, monkeypatch):
    from core.integrations.operational_gl_bridge import post_night_audit_daily_to_gl
    from domains.accounting import gl_router as gl
    from domains.spa.package_tax import package_breakdown

    db = ledger_db
    await seed(db, original=False)
    await db.gl_accounts.update_one({"tenant_id": "hotel", "code": "340"}, {"$set": {"type": "liability"}})
    monkeypatch.setattr(gl, "db", db)
    monkeypatch.setattr(gl, "log_audit_event", AsyncMock())
    user = SimpleNamespace(tenant_id="hotel", role="finance", id="tester")
    for code, name in (("600.01", "Spa"), ("600.02", "Restoran")):
        await gl.create_account(gl.AccountIn(code=code, name=name, type="revenue", parent_code="600"), user)
    mapping = {"spa_package_spa_account_code": "600.01", "spa_package_dining_account_code": "600.02"}
    for invalid in (None, "600.01", "100", "600", "missing"):
        with pytest.raises(HTTPException) as exc:
            await gl.update_operational_gl_mapping(gl.OperationalMappingIn(**{**mapping, "spa_package_dining_account_code": invalid}), user)
        assert exc.value.status_code == 409
    await gl.update_operational_gl_mapping(gl.OperationalMappingIn(**mapping), user)
    sale_day = "2026-11-16"
    await db.folio_charges.insert_one({"tenant_id": "hotel", "id": "zen", "business_date": sale_day,
        "folio_id": "guest", "currency": "TRY", "charge_category": "spa_package", "amount": 2763.64,
        "total": 3200, "vat_amount": 436.36, "tax_amount": 0,
        "package_tax": {"currency": "TRY", **package_breakdown(3200, 1920, 20, 10)}})
    for _ in range(2):
        result = await post_night_audit_daily_to_gl(db, "hotel", sale_day, run_id="new-close")
        assert result["charge_total"] == 3200
    query = {"tenant_id": "hotel", "source_ref": "new-close"}
    assert await db.gl_journal_entries.count_documents(query) == 1
    posted = await db.gl_journal_entries.find_one(query)
    assert {row["account_code"]: row["credit"] for row in posted["lines"] if row["credit"]} == {
        "600.01": 1600, "600.02": 1163.64, "391": 436.36}
    assert await db.folio_charges.count_documents({"tenant_id": "hotel", "folio_id": "guest"}) == 1
    await db.night_audit_runs.insert_one({"tenant_id": "hotel", "id": "new-close", "business_date": sale_day, "status": "completed"})
    rates = {**RATES, "business_date": sale_day}
    await gl.update_operational_gl_mapping(gl.OperationalMappingIn(
        spa_package_spa_account_code=None, spa_package_dining_account_code=None), user)
    previous = await v.preview_daily_valuation(db, "hotel", "new-close", rates)
    assert previous["manifest"]["mapping"]["spa_package_spa_account_code"] == "600.01"
    assert previous["manifest"]["mapping"]["spa_package_dining_account_code"] == "600.02"
    replay = await post_night_audit_daily_to_gl(db, "hotel", sale_day, run_id="new-close")
    assert replay["entry"]["id"] == posted["id"]


async def test_month_close_rejects_stale_trial_balance_and_preserves_closed_period(ledger_db, monkeypatch):
    from domains.accounting import gl_router
    from shared_kernel.gl_periods import ensure_calendar_year_periods

    db = ledger_db
    tenant = "month-close-hotel"
    actor = SimpleNamespace(tenant_id=tenant, role="admin", id="controller")
    monkeypatch.setattr(gl_router, "db", db)
    monkeypatch.setattr(gl_router, "log_audit_event", AsyncMock())
    await ensure_calendar_year_periods(db, tenant, 2027)
    await db.gl_accounts.insert_many([
        {"tenant_id": tenant, "code": "120", "type": "asset", "active": True},
        {"tenant_id": tenant, "code": "102", "type": "asset", "active": True},
    ])
    payload = {"date": "2027-01-31", "memo": "EUR tahsilat", "idempotency_key": "receipt",
                   "lines": [{"account_code": "102", "debit": 550, "currency": "EUR",
                           "foreign_amount": 10, "exchange_rate": 55},
                          {"account_code": "120", "credit": 550, "currency": "EUR",
                           "foreign_amount": 10, "exchange_rate": 55}]}
    period_id = f"{tenant}:2027:01"
    action = gl_router.PeriodActionIn(reason="Ay kapanışı")
    original_trial = gl_router.compute_trial_balance
    trial_observed, journal_posted = asyncio.Event(), asyncio.Event()
    calls = 0

    async def intercept_trial(*args, **kwargs):
        nonlocal calls
        balance = await original_trial(*args, **kwargs)
        calls += 1
        if calls == 2:
            trial_observed.set()
            await asyncio.wait_for(journal_posted.wait(), timeout=10)
        return balance

    monkeypatch.setattr(gl_router, "compute_trial_balance", intercept_trial)
    close = asyncio.create_task(gl_router.close_period(period_id, action, actor))
    try:
        await asyncio.wait_for(trial_observed.wait(), timeout=10)
        receipt = await post_journal_entry(db, tenant, **payload)
    finally:
        journal_posted.set()
    with pytest.raises(HTTPException) as changed:
        await close
    assert changed.value.status_code == 409
    closed = (await gl_router.close_period(period_id, action, actor))["period"]
    assert closed["closing_trial_balance"] == (await original_trial(db, tenant, as_of="2027-01-31"))["totals"]
    assert (await post_journal_entry(db, tenant, **payload))["id"] == receipt["id"]
    late = {**payload, "idempotency_key": "refund", "memo": "EUR kısmi iade",
            "lines": [{"account_code": line["account_code"], "debit" if line.get("credit") else "credit": 220,
                       "currency": "EUR", "foreign_amount": 4, "exchange_rate": 55} for line in payload["lines"]]}
    with pytest.raises(GLPostingError, match="dönemi kapalı"):
        await post_journal_entry(db, tenant, **late)
    await post_journal_entry(db, tenant, **{**late, "date": "2027-02-01"})
    balance = await original_trial(db, tenant, as_of="2027-02-28")
    assert balance["totals"]["balanced"]
    assert {row["account_code"]: row["debit_balance_minor"] - row["credit_balance_minor"] for row in balance["rows"]} == {
        "102": 33000, "120": -33000,
    }
    assert (await gl_router.journal_integrity_audit(2027, actor))["healthy"]
