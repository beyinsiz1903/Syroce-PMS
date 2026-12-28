from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from core.integrations import operational_gl_bridge as bridge


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, _limit):
        return self.rows


def _collection(*, one=None, rows=None):
    return SimpleNamespace(
        find_one=AsyncMock(return_value=one),
        find=Mock(return_value=_Cursor(rows or [])),
        update_one=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_night_audit_bridge_posts_daily_accrual_and_collections(monkeypatch):
    mapping = {**bridge.DEFAULT_MAPPING, "tenant_id": "tenant-a", "enabled": True}
    database = SimpleNamespace(
        gl_operational_mappings=_collection(one=mapping),
        folio_charges=_collection(rows=[{"total": 110, "tax_amount": 10, "currency": "TRY"}]),
        payments=_collection(rows=[{"amount": 110, "method": "cash", "currency": "TRY"}]),
        night_audit_runs=_collection(),
    )
    post = AsyncMock(return_value={"id": "journal-1", "entry_no": "YEV-2026-00000001"})
    monkeypatch.setattr(bridge, "post_journal_entry", post)

    result = await bridge.post_night_audit_daily_to_gl(
        database,
        "tenant-a",
        "2026-08-21",
        run_id="run-1",
    )

    assert result["status"] == "posted"
    kwargs = post.await_args.kwargs
    assert kwargs["idempotency_key"] == "operational-daily:2026-08-21"
    assert kwargs["source"] == "night_audit"
    assert kwargs["lines"] == [
        {"account_code": "120", "debit": 110.0, "memo": "Günlük folio tahakkukları"},
        {"account_code": "600", "credit": 100.0, "memo": "Günlük oda/PMS geliri"},
        {"account_code": "391", "credit": 10.0, "memo": "Günlük hesaplanan vergi"},
        {"account_code": "100", "debit": 110.0, "memo": "Günlük tahsilatlar"},
        {"account_code": "120", "credit": 110.0, "memo": "Günlük folio tahsilat kapaması"},
    ]
    database.night_audit_runs.update_one.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(("account", "reason"), [(None, "no_ledger"), ({"_id": 1}, "not_configured")])
async def test_night_audit_bridge_is_disabled_until_configured(monkeypatch, account, reason):
    database = SimpleNamespace(
        gl_operational_mappings=_collection(one=None),
        gl_accounts=_collection(one=account),
        night_audit_runs=_collection(),
    )
    post = AsyncMock()
    monkeypatch.setattr(bridge, "post_journal_entry", post)

    result = await bridge.post_night_audit_daily_to_gl(
        database,
        "tenant-a",
        "2026-08-21",
        run_id="run-1",
    )

    # Only a hotel that keeps a ledger is warned that revenue was not posted.
    assert result == {"status": "skipped", "reason": reason}
    assert database.night_audit_runs.update_one.await_args.args[1] == {"$set": {"gl_bridge_status": reason}}
    post.assert_not_awaited()


@pytest.mark.asyncio
async def test_try_department_vat_and_room_accommodation_tax_are_not_revenue(monkeypatch):
    mapping = {**bridge.DEFAULT_MAPPING, "enabled": True, "accommodation_tax_account_code": "360.02"}
    database = SimpleNamespace(gl_operational_mappings=_collection(one=mapping),
        folio_charges=_collection(rows=[
            {"total": 750, "amount": 625, "vat_amount": 125, "tax_amount": 0, "tax_breakdown": {"vat": 125}, "currency": "TRY"},
            {"total": 111, "amount": 100, "tax_amount": 11, "tax_breakdown": {"vat": 10, "accommodation_tax": 1}, "currency": "TRY"}]),
        payments=_collection(), night_audit_runs=_collection())
    post = AsyncMock(return_value={"id": "journal"})
    monkeypatch.setattr(bridge, "post_journal_entry", post)
    await bridge.post_night_audit_daily_to_gl(database, "t", "2026-10-25", run_id="run")
    lines = post.await_args.kwargs['lines']
    assert {r['account_code']: r.get('credit', r.get('debit')) for r in lines} == {
        '120': 861, '600': 725, '391': 135, '360.02': 1}
    database.night_audit_runs.update_one.assert_awaited_once()


@pytest.mark.asyncio
async def test_night_audit_does_not_post_mice_settlements_twice(monkeypatch):
    database = SimpleNamespace(
        gl_operational_mappings=_collection(one={**bridge.DEFAULT_MAPPING, "enabled": True}),
        folio_charges=_collection(),
        payments=_collection(rows=[{"amount": 90, "method": "cash", "mice_event_id": "event", "gl_journal_entry_id": "already-posted"}]),
        night_audit_runs=_collection(),
    )
    post = AsyncMock()
    monkeypatch.setattr(bridge, "post_journal_entry", post)
    assert await bridge.post_night_audit_daily_to_gl(database, "tenant-a", "2026-10-21", run_id="run") == {"status": "skipped", "reason": "no_activity"}
    post.assert_not_awaited()


@pytest.mark.asyncio
async def test_direct_pos_bridge_posts_settlement_revenue_and_tax(monkeypatch):
    mapping = {**bridge.DEFAULT_MAPPING, "tenant_id": "tenant-a", "enabled": True}
    database = SimpleNamespace(
        gl_operational_mappings=_collection(one=mapping),
        pos_transactions=_collection(),
    )
    post = AsyncMock(return_value={"id": "journal-pos", "entry_no": "YEV-2026-00000002"})
    monkeypatch.setattr(bridge, "post_journal_entry", post)
    transaction = {
        "id": "txn-1",
        "order_id": "order-1",
        "order_number": "42",
        "transaction_date": "2026-08-21",
        "total_amount": 220,
        "payment_method": "card",
    }

    result = await bridge.post_direct_pos_to_gl(
        database,
        "tenant-a",
        transaction=transaction,
        order={"tax_amount": 20},
        posted_to_folio=False,
        actor="cashier-1",
    )

    assert result["status"] == "posted"
    kwargs = post.await_args.kwargs
    assert kwargs["idempotency_key"] == "pos-direct:order-1"
    assert kwargs["lines"] == [
        {"account_code": "108", "debit": 220.0, "memo": "POS tahsilatı"},
        {"account_code": "600", "credit": 200.0, "memo": "POS geliri"},
        {"account_code": "391", "credit": 20.0, "memo": "POS hesaplanan vergi"},
    ]


@pytest.mark.asyncio
async def test_direct_pos_bridge_posts_each_mixed_payment_to_its_account(monkeypatch):
    mapping = {**bridge.DEFAULT_MAPPING, "tenant_id": "tenant-a", "enabled": True}
    database = SimpleNamespace(gl_operational_mappings=_collection(one=mapping), pos_transactions=_collection())
    post = AsyncMock(return_value={"id": "journal-mixed"})
    monkeypatch.setattr(bridge, "post_journal_entry", post)

    await bridge.post_direct_pos_to_gl(
        database,
        "tenant-a",
        transaction={
            "id": "txn-mixed", "order_id": "order-mixed", "transaction_date": "2026-09-30",
            "total_amount": 220, "payment_method": "mixed",
            "payment_breakdown": [{"method": "cash", "amount": 100}, {"method": "card", "amount": 120}],
        },
        order={"tax_amount": 20},
        posted_to_folio=False,
        actor="cashier-1",
    )

    assert post.await_args.kwargs["lines"] == [
        {"account_code": "100", "debit": 100.0, "memo": "POS cash tahsilatı"},
        {"account_code": "108", "debit": 120.0, "memo": "POS card tahsilatı"},
        {"account_code": "600", "credit": 200.0, "memo": "POS geliri"},
        {"account_code": "391", "credit": 20.0, "memo": "POS hesaplanan vergi"},
    ]


@pytest.mark.asyncio
async def test_pos_refund_reverses_mixed_settlement_revenue_and_tax(monkeypatch):
    mapping = {**bridge.DEFAULT_MAPPING, "tenant_id": "tenant-a", "enabled": True}
    database = SimpleNamespace(gl_operational_mappings=_collection(one=mapping), pos_transactions=_collection())
    post = AsyncMock(return_value={"id": "journal-refund"})
    monkeypatch.setattr(bridge, "post_journal_entry", post)

    await bridge.post_direct_pos_refund_to_gl(
        database, "tenant-a",
        refund={"id": "refund-1", "order_id": "order-1", "transaction_date": "2026-09-30", "total_amount": -110},
        original_transaction={"total_amount": 220, "payment_method": "mixed", "payment_breakdown": [{"method": "cash", "amount": 100}, {"method": "card", "amount": 120}]},
        order={"tax_amount": 20}, actor="manager-1",
    )

    assert post.await_args.kwargs["lines"] == [
        {"account_code": "600", "debit": 100.0, "memo": "POS satış iadesi"},
        {"account_code": "391", "debit": 10.0, "memo": "POS iade vergi ters kaydı"},
        {"account_code": "100", "credit": 50.0, "memo": "POS iade tahsilat ters kaydı"},
        {"account_code": "108", "credit": 60.0, "memo": "POS iade tahsilat ters kaydı"},
    ]


@pytest.mark.asyncio
async def test_room_charge_pos_skips_direct_gl_to_prevent_double_post(monkeypatch):
    database = SimpleNamespace(gl_operational_mappings=_collection(one={**bridge.DEFAULT_MAPPING, "enabled": True}))
    post = AsyncMock()
    monkeypatch.setattr(bridge, "post_journal_entry", post)

    result = await bridge.post_direct_pos_to_gl(
        database,
        "tenant-a",
        transaction={},
        order={},
        posted_to_folio=True,
        actor="cashier-1",
    )

    assert result == {"status": "skipped", "reason": "folio_path"}
    post.assert_not_awaited()


@pytest.mark.asyncio
async def test_full_comp_pos_is_auditable_no_activity_not_a_bridge_failure(monkeypatch):
    mapping = {**bridge.DEFAULT_MAPPING, "tenant_id": "tenant-a", "enabled": True}
    database = SimpleNamespace(
        gl_operational_mappings=_collection(one=mapping),
        pos_transactions=_collection(),
    )
    post = AsyncMock()
    monkeypatch.setattr(bridge, "post_journal_entry", post)

    result = await bridge.post_direct_pos_to_gl(
        database,
        "tenant-a",
        transaction={
            "id": "txn-comp",
            "order_id": "order-comp",
            "transaction_date": "2026-09-09",
            "total_amount": 0,
            "payment_method": "complimentary",
        },
        order={"tax_amount": 0},
        posted_to_folio=False,
        actor="cashier-1",
    )

    assert result == {"status": "skipped", "reason": "no_activity"}
    post.assert_not_awaited()
    database.pos_transactions.update_one.assert_awaited_once_with(
        {"tenant_id": "tenant-a", "id": "txn-comp"},
        {"$set": {"gl_bridge_status": "no_activity"}},
    )


@pytest.mark.asyncio
async def test_discounted_pos_posts_the_settled_net_and_recomputed_tax(monkeypatch):
    mapping = {**bridge.DEFAULT_MAPPING, "tenant_id": "tenant-a", "enabled": True}
    database = SimpleNamespace(
        gl_operational_mappings=_collection(one=mapping),
        pos_transactions=_collection(),
    )
    post = AsyncMock(return_value={"id": "journal-discount"})
    monkeypatch.setattr(bridge, "post_journal_entry", post)

    await bridge.post_direct_pos_to_gl(
        database,
        "tenant-a",
        transaction={
            "id": "txn-discount",
            "order_id": "order-discount",
            "order_number": "43",
            "transaction_date": "2026-09-09",
            "total_amount": 180,
            "payment_method": "cash",
        },
        order={"tax_amount": 15},
        posted_to_folio=False,
        actor="cashier-1",
    )

    assert post.await_args.kwargs["lines"] == [
        {"account_code": "100", "debit": 180.0, "memo": "POS tahsilatı"},
        {"account_code": "600", "credit": 165.0, "memo": "POS geliri"},
        {"account_code": "391", "credit": 15.0, "memo": "POS hesaplanan vergi"},
    ]


@pytest.mark.asyncio
async def test_night_audit_matrix_splits_cash_and_card_and_excludes_voids(monkeypatch):
    mapping = {**bridge.DEFAULT_MAPPING, "tenant_id": "tenant-a", "enabled": True}
    charges = _collection(rows=[{"total": 330, "tax_amount": 30, "currency": "TRY"}])
    payments = _collection(rows=[
        {"amount": 110, "method": "cash", "currency": "TRY"},
        {"amount": 220, "method": "card", "currency": "TRY"},
    ])
    database = SimpleNamespace(
        gl_operational_mappings=_collection(one=mapping),
        folio_charges=charges,
        payments=payments,
        night_audit_runs=_collection(),
    )
    post = AsyncMock(return_value={"id": "journal-split"})
    monkeypatch.setattr(bridge, "post_journal_entry", post)

    result = await bridge.post_night_audit_daily_to_gl(
        database,
        "tenant-a",
        "2026-09-09",
        run_id="run-split",
    )

    assert result["charge_total"] == 330
    assert result["payment_total"] == 330
    assert post.await_args.kwargs["lines"] == [
        {"account_code": "120", "debit": 330.0, "memo": "Günlük folio tahakkukları"},
        {"account_code": "600", "credit": 300.0, "memo": "Günlük oda/PMS geliri"},
        {"account_code": "391", "credit": 30.0, "memo": "Günlük hesaplanan vergi"},
        {"account_code": "100", "debit": 110.0, "memo": "Günlük tahsilatlar"},
        {"account_code": "108", "debit": 220.0, "memo": "Günlük tahsilatlar"},
        {"account_code": "120", "credit": 330.0, "memo": "Günlük folio tahsilat kapaması"},
    ]

    charge_filter = charges.find.call_args.args[0]
    payment_filter = payments.find.call_args.args[0]
    assert charge_filter["tenant_id"] == payment_filter["tenant_id"] == "tenant-a"
    assert charge_filter["voided"] == payment_filter["voided"] == {"$ne": True}
    assert charge_filter["$or"][0] == payment_filter["$or"][0] == {"business_date": {"$gte": "2026-09-09", "$lt": "2026-09-10"}}


@pytest.mark.asyncio
@pytest.mark.parametrize("configured", [True, False])
async def test_package_and_room_revenue_agree_in_both_day_close_paths(monkeypatch, configured):
    from core.integrations import operational_gl_valuation as valuation
    from domains.spa.package_tax import package_breakdown

    day = "2026-11-15"
    mapping = {**bridge.DEFAULT_MAPPING, "enabled": True}
    if configured:
        mapping.update(spa_package_spa_account_code="600.01", spa_package_dining_account_code="600.02")
    package = {"id": "pkg", "currency": "TRY", "charge_category": "spa_package",
               "total": 3200, "amount": 2763.64, "vat_amount": 436.36, "tax_amount": 0,
               "package_tax": {"currency": "TRY", **package_breakdown(3200, 1920, 20, 10)}}
    sources = [package, {"id": "room", "total": 110, "tax_amount": 10, "currency": "TRY"}]
    db = SimpleNamespace(gl_journal_entries=_collection(), gl_operational_mappings=_collection(one=mapping), folio_charges=_collection(rows=sources),
                         payments=_collection(), night_audit_runs=_collection())
    post = AsyncMock(return_value={"id": "j", "entry_no": "1"})
    monkeypatch.setattr(bridge, "post_journal_entry", post)
    await bridge.post_night_audit_daily_to_gl(db, "hotel", day, run_id="run")
    rates = valuation.normalized_valuation(day, {"business_date": day, "base_currency": "TRY", "rates_to_try": {}, "reference": "pilot"})
    plan = valuation.build_plan(sources, [], mapping, rates)
    expected = {"391": 446.36, "600": 2863.64}
    if configured:
        expected.update({"600": 100, "600.01": 1600, "600.02": 1163.64})
    for lines in (post.await_args.kwargs["lines"], plan["lines"]):
        assert {row["account_code"]: row["credit"] for row in lines if row.get("credit")} == expected
        assert sum(row.get("debit", 0) for row in lines) == 3310
    assert post.await_args.kwargs["idempotency_key"] == "operational-daily:" + day
    if configured:
        package["package_tax"]["lines"][0]["net"] += 1
        with pytest.raises(bridge.SourceValuationRequired):
            await bridge.post_night_audit_daily_to_gl(db, "hotel", day, run_id="run")
        post.assert_awaited_once()
