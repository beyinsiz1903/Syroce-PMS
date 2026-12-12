"""Night posting must atomically refresh the same projection as departments."""
from unittest.mock import AsyncMock

import pytest
from pymongo.errors import OperationFailure

from core import booking_payment_state
from core import night_audit_hardened as audit
from tests.test_pos_final_consistency_replica import db  # noqa: F401


async def seed(db, monkeypatch):  # noqa: F811 - pytest fixture injection
    monkeypatch.setattr(audit, 'db', db)
    monkeypatch.setattr(audit, 'client', db.client)
    for name in ('night_audit_run_items', 'pms_audit_trail', 'folios', 'bookings', 'folio_charges'):
        if name not in await db.list_collection_names():
            await db.create_collection(name)
    await db.bookings.insert_one({'id': 'b', 'tenant_id': 't', 'status': 'checked_in', 'currency': 'TRY',
        'total_amount': 200, 'balance': 150, 'payment_status': 'partial'})
    await db.folios.insert_one({'id': 'f', 'tenant_id': 't', 'booking_id': 'b', 'status': 'open', 'balance': -50})
    await db.payments.insert_one({'id': 'p', 'tenant_id': 't', 'folio_id': 'f', 'booking_id': 'b', 'amount': 50, 'method': 'cash'})
    item = {'id': 'i', 'tenant_id': 't', 'run_id': 'r', 'booking_id': 'b', 'folio_id': 'f',
        'status': 'pending', 'posting_type': 'room_charge', 'posting_date': '2026-10-18', 'amount': 90, 'tax_amount': 10,
        'tax_breakdown': {'vat': 10}, 'total': 100, 'currency': 'TRY'}
    await db.night_audit_run_items.insert_one(dict(item))
    return item


@pytest.mark.asyncio
async def test_room_post_updates_balance_projection_in_same_transaction(db, monkeypatch):  # noqa: F811 - pytest fixture injection
    item = await seed(db, monkeypatch)
    assert await audit._post_room_charge_item('t', item, 'r')
    row = await db.bookings.find_one({'id': 'b'})
    assert row['balance'] == 50 and row['collected_amount'] == 50 and row['payment_status'] == 'partial'
    assert (await db.folios.find_one({'id': 'f'}))['balance'] == 50
    assert not await audit._post_room_charge_item('t', item, 'r')
    assert await db.folio_charges.count_documents({}) == 1


@pytest.mark.asyncio
async def test_projection_failure_cannot_leave_acknowledged_room_debt(db, monkeypatch):  # noqa: F811 - pytest fixture injection
    item = await seed(db, monkeypatch)
    monkeypatch.setattr(booking_payment_state, 'refresh_booking_payment_state', AsyncMock(side_effect=RuntimeError('projection unavailable')))
    assert not await audit._post_room_charge_item('t', item, 'r')
    assert await db.folio_charges.count_documents({}) == 0
    assert (await db.folios.find_one({'id': 'f'}))['balance'] == -50
    assert (await db.night_audit_run_items.find_one({'id': 'i'}))['status'] == 'failed'


@pytest.mark.asyncio
async def test_mixed_currency_simulation_never_returns_nominal_money_sum(db):  # noqa: F811 - pytest fixture injection
    from tests.test_night_audit_hardening import BD, PROPERTY, TENANT, _call_engine, _seed_booking
    await _call_engine('ensure_night_audit_indexes', db.client, db)
    await _seed_booking(db, room_rate=1000)
    foreign = await _seed_booking(db, room_rate=100)
    await db.bookings.update_one({'id': foreign['booking_id']}, {'$set': {'currency': 'EUR'}})
    await db.tenant_settings.insert_one({'tenant_id': TENANT, 'business_date': BD})
    result = await _call_engine('start_night_audit', db.client, db, TENANT, PROPERTY, BD, 'manual', {'id': 'tester'}, dry_run=True)
    assert result['success'] and result['projected_total_by_currency'] == {'TRY': 1000, 'EUR': 100}
    assert result['projected_total'] is result['total_room_revenue'] is result['total_tax_amount'] is None
    assert await db.folio_charges.count_documents({'tenant_id': TENANT}) == 0


@pytest.mark.asyncio
async def test_new_room_night_routes_without_moving_existing_receipt(db, monkeypatch):  # noqa: F811 - pytest fixture injection
    item = await seed(db, monkeypatch)
    await db.folios.update_one({'id': 'f'}, {'$set': {'currency': 'TRY'}})
    await db.tenant_settings.update_one({'tenant_id': 't'}, {'$set': {'business_date': '2026-10-18'}})
    await db.folios.insert_one({'tenant_id': 't', 'id': 'target', 'booking_id': 'b', 'status': 'open', 'currency': 'TRY', 'balance': 0})
    await db.folio_routing.insert_one({'tenant_id': 't', 'id': 'rule', 'source_folio_id': 'f', 'dest_folio_id': 'target',
        'active': True, 'apply_to_future': True, 'charge_codes': ['ROOM']})
    assert await audit._post_room_charge_item('t', item, 'r')
    charge = await db.folio_charges.find_one({'run_item_id': 'i'})
    assert charge['folio_id'] == 'target' and charge['routing_source_folio_id'] == 'f'
    assert (await db.folios.find_one({'id': 'f'}))['balance'] == -50
    assert (await db.folios.find_one({'id': 'target'}))['balance'] == 100
    assert (await db.payments.find_one({'id': 'p'}))['folio_id'] == 'f'
    assert not await audit._post_room_charge_item('t', item, 'r')
    assert await db.folio_charges.count_documents({}) == 1


@pytest.mark.asyncio
async def test_transient_conflict_retries_room_post_without_duplicate_charge(db, monkeypatch):  # noqa: F811
    item = await seed(db, monkeypatch)
    refresh = booking_payment_state.refresh_booking_payment_state
    conflict = OperationFailure("QA transient write conflict", code=112,
        details={"errorLabels": ["TransientTransactionError"]})
    calls = 0

    async def refresh_after_conflict(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise conflict
        return await refresh(*args, **kwargs)

    monkeypatch.setattr(booking_payment_state, 'refresh_booking_payment_state', refresh_after_conflict)
    assert await audit._post_room_charge_item('t', item, 'r')
    assert calls == 2
    assert await db.folio_charges.count_documents({'run_item_id': 'i'}) == 1
    assert await db.pms_audit_trail.count_documents({'action': 'night_audit_room_charge'}) == 1
    assert (await db.night_audit_run_items.find_one({'id': 'i'}))['status'] == 'posted'
    assert (await db.folios.find_one({'id': 'f'}))['balance'] == 50
    assert (await db.bookings.find_one({'id': 'b'}))['balance'] == 50
