from copy import deepcopy

import pytest
from fastapi import HTTPException

from core.integrations import department_tax_review as review
from core.integrations.operational_gl_valuation import source_tax_components

pytest_plugins = ('tests.test_report_ledger_mongo_acceptance',)

SOURCE = {'id': 'parking-charge', 'tenant_id': 'hotel', 'booking_id': 'stay', 'folio_id': 'folio',
          'source_transport_booking_id': 'parking', 'charge_category': 'parking', 'amount': 150,
          'total': 150, 'currency': 'TRY', 'business_date': '2026-11-10'}
REF = 'User-authorized synthetic inclusive VAT20 test, not fiscal certification'


def test_inclusive_tax_preserves_gross_and_requires_missing_source_evidence():
    source = deepcopy(SOURCE)
    plan = review.tax_plan(source, '20', REF)
    assert source == SOURCE
    assert (plan['gross'], plan['net'], plan['vat']) == (150, 125, 25)
    assert source_tax_components({**source, **plan['patch']}) == (2500, 0)
    for change in ({'tax_amount': 0}, {'vat_amount': 0}, {'tax_breakdown': {'vat': 0}},
                   {'voided': True}, {'total': 149}, {'charge_category': 'laundry'}):
        with pytest.raises(HTTPException):
            review.tax_plan({**source, **change}, '20', REF)


@pytest.mark.asyncio
async def test_transactional_review_replay_scope_drift_and_no_money_creation(ledger_db, monkeypatch):
    db = ledger_db
    from core import audit_chain
    monkeypatch.setattr(audit_chain, '_system_db', lambda: db)
    await db.night_audit_runs.insert_one({'tenant_id': 'hotel', 'id': 'run', 'business_date': '2026-11-10', 'status': 'completed'})
    await db.folio_charges.insert_one(deepcopy(SOURCE))
    await db.transport_bookings.insert_one({'tenant_id': 'hotel', 'id': 'parking', 'kind': 'parking_spot', 'status': 'reserved', 'currency': 'TRY', 'total': 150, 'booking_id': 'stay'})
    plan, _ = await review.preview(db, 'hotel', 'run', SOURCE['id'], '20', REF)
    payload = {'source_id': SOURCE['id'], 'vat_rate': '20', 'reference': REF, 'expected_preview_hash': plan['preview_hash']}
    bad = {**payload, 'expected_preview_hash': '0' * 64}
    with pytest.raises(HTTPException):
        await review.apply(db, 'hotel', 'run', bad, 'operator')
    assert (await db.folio_charges.find_one({'id': SOURCE['id']}))['amount'] == 150
    result = await review.apply(db, 'hotel', 'run', payload, 'operator')
    assert result['status'] == 'applied'
    assert (await review.apply(db, 'hotel', 'run', payload, 'operator'))['status'] == 'already_applied'
    changed = await db.folio_charges.find_one({'id': SOURCE['id']})
    assert (changed['amount'], changed['total'], changed['vat_amount']) == (125, 150, 25)
    assert await db.audit_logs.count_documents({'action': 'department_tax_reviewed'}) == 1
    assert await db.payments.count_documents({}) == await db.gl_journal_entries.count_documents({}) == 0
    with pytest.raises(HTTPException):
        await review.preview(db, 'other', 'run', SOURCE['id'], '20', REF)
    await db.folio_charges.update_one({'id': SOURCE['id']}, {'$set': {'total': 151}})
    with pytest.raises(HTTPException):
        await review.apply(db, 'hotel', 'run', payload, 'operator')


@pytest.mark.asyncio
async def test_posted_source_is_never_rewritten(ledger_db):
    db = ledger_db
    await db.night_audit_runs.insert_one({'tenant_id': 'hotel', 'id': 'run', 'business_date': '2026-11-10', 'status': 'completed'})
    await db.folio_charges.insert_one(deepcopy(SOURCE))
    await db.transport_bookings.insert_one({'tenant_id': 'hotel', 'id': 'parking', 'kind': 'parking_spot', 'status': 'reserved', 'currency': 'TRY', 'total': 150, 'booking_id': 'stay'})
    await db.gl_journal_entries.insert_one({'tenant_id': 'hotel', 'status': 'posted', 'source_manifest': {'sources': [{'id': SOURCE['id']}]}})
    with pytest.raises(HTTPException, match='Muhasebeleşmiş'):
        await review.preview(db, 'hotel', 'run', SOURCE['id'], '20', REF)
    assert (await db.folio_charges.find_one({'id': SOURCE['id']}))['amount'] == 150


@pytest.mark.asyncio
async def test_closed_period_and_wrong_source_day_stay_read_only(ledger_db):
    db = ledger_db
    await db.night_audit_runs.insert_one({'tenant_id': 'hotel', 'id': 'run', 'business_date': '2026-11-10', 'status': 'completed'})
    await db.folio_charges.insert_one(deepcopy(SOURCE))
    await db.transport_bookings.insert_one({'tenant_id': 'hotel', 'id': 'parking', 'kind': 'parking_spot', 'status': 'reserved', 'currency': 'TRY', 'total': 150, 'booking_id': 'stay'})
    await db.gl_periods.insert_one({'tenant_id': 'hotel', 'start_date': '2026-11-01', 'end_date': '2026-11-30', 'status': 'closed'})
    with pytest.raises(HTTPException, match='Kapalı mali'):
        await review.preview(db, 'hotel', 'run', SOURCE['id'], '20', REF)
    assert await db.department_tax_reviews.count_documents({}) == 0


@pytest.mark.asyncio
async def test_audit_failure_rolls_back_tax_completion(ledger_db, monkeypatch):
    db = ledger_db
    await db.night_audit_runs.insert_one({'tenant_id': 'hotel', 'id': 'run', 'business_date': '2026-11-10', 'status': 'completed'})
    await db.folio_charges.insert_one(deepcopy(SOURCE))
    await db.transport_bookings.insert_one({'tenant_id': 'hotel', 'id': 'parking', 'kind': 'parking_spot', 'status': 'reserved', 'currency': 'TRY', 'total': 150})
    plan, _ = await review.preview(db, 'hotel', 'run', SOURCE['id'], '20', REF)
    async def failed(*args, **kwargs):
        raise RuntimeError('audit unavailable')
    monkeypatch.setattr(review, 'append_audit_log', failed)
    with pytest.raises(RuntimeError):
        await review.apply(db, 'hotel', 'run', {'source_id': SOURCE['id'], 'vat_rate': '20', 'reference': REF, 'expected_preview_hash': plan['preview_hash']}, 'operator')
    assert (await db.folio_charges.find_one({'id': SOURCE['id']}))['amount'] == 150
    assert await db.department_tax_reviews.count_documents({}) == 0


@pytest.mark.asyncio
async def test_concierge_review_requires_completed_exact_source_and_preserves_600_gross(ledger_db, monkeypatch):
    db = ledger_db
    from core import audit_chain
    monkeypatch.setattr(audit_chain, '_system_db', lambda: db)
    source = {**SOURCE, 'id': 'tour-charge', 'charge_category': 'concierge', 'total': 600, 'amount': 600,
              'source_concierge_request_id': 'tour'}
    source.pop('source_transport_booking_id')
    linked = {'_id': 'tour', 'tenant_id': 'hotel', 'status': 'completed', 'booking_id': 'stay',
              'folio_id': 'folio', 'folio_charge_id': 'tour-charge', 'amount': 600, 'currency': 'TRY'}
    await db.night_audit_runs.insert_one({'tenant_id': 'hotel', 'id': 'run', 'business_date': '2026-11-10', 'status': 'completed'})
    await db.folio_charges.insert_one(deepcopy(source))
    await db.concierge_requests.insert_one(linked)
    plan, _ = await review.preview(db, 'hotel', 'run', 'tour-charge', '20', REF)
    assert (plan['net'], plan['vat'], plan['gross']) == (500, 100, 600)
    payload = {'source_id': 'tour-charge', 'vat_rate': '20', 'reference': REF, 'expected_preview_hash': plan['preview_hash']}
    await db.concierge_requests.update_one({'_id': 'tour'}, {'$set': {'amount': 601}})
    with pytest.raises(HTTPException):
        await review.apply(db, 'hotel', 'run', payload, 'operator')
    await db.concierge_requests.update_one({'_id': 'tour'}, {'$set': {'amount': 600}})
    assert (await review.apply(db, 'hotel', 'run', payload, 'operator'))['status'] == 'applied'
    assert (await db.folio_charges.find_one({'id': 'tour-charge'}))['total'] == 600
    assert (await db.concierge_requests.find_one({'_id': 'tour'}))['amount'] == 600
    assert await db.payments.count_documents({}) == await db.gl_journal_entries.count_documents({}) == 0


@pytest.mark.asyncio
async def test_transfer_review_matches_vehicle_source_and_preserves_inclusive_gross(ledger_db):
    db = ledger_db
    source = {**SOURCE, 'charge_category': 'transfer', 'total': 850, 'amount': 850}
    await db.night_audit_runs.insert_one({'tenant_id': 'hotel', 'id': 'run', 'business_date': '2026-11-10', 'status': 'completed'})
    await db.folio_charges.insert_one(source)
    await db.transport_bookings.insert_one({'tenant_id': 'hotel', 'id': 'parking', 'kind': 'transfer_vehicle',
        'status': 'reserved', 'currency': 'TRY', 'total': 850, 'booking_id': 'stay'})
    plan, _ = await review.preview(db, 'hotel', 'run', SOURCE['id'], '20', REF)
    assert (plan['net'], plan['vat'], plan['gross']) == (708.33, 141.67, 850)
    await db.transport_bookings.update_one({'id': 'parking'}, {'$set': {'kind': 'parking_spot'}})
    with pytest.raises(HTTPException):
        await review.preview(db, 'hotel', 'run', SOURCE['id'], '20', REF)


@pytest.mark.asyncio
async def test_historical_spa_package_review_uses_sale_day_tariff_and_posts_closed_day_once(ledger_db, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from core import audit_chain
    from core.integrations import operational_gl_bridge as bridge
    from routers import spa_dining_packages as packages
    from routers.finance.accounting import folio_charge_to_invoice_items

    db = ledger_db
    day = '2026-11-15'
    scope = {'tenant_id': 'hotel'}
    monkeypatch.setattr(audit_chain, '_system_db', lambda: db)
    monkeypatch.setattr(packages, 'get_system_db', lambda: db)
    monkeypatch.setattr(packages, 'get_tenant_currency', AsyncMock(return_value=('TRY', '₺')))
    actor = SimpleNamespace(tenant_id='hotel', id='accounting')
    await db.tenant_settings.insert_one({**scope, 'business_date': '2026-11-16'})
    await db.night_audit_runs.insert_one({**scope, 'id': 'closed', 'business_date': day, 'status': 'completed'})
    await db.gl_operational_mappings.insert_one({**scope, **bridge.DEFAULT_MAPPING, 'enabled': True})
    await db.gl_accounts.insert_many([{**scope, 'code': code, 'name': code, 'active': True} for code in ('120', '600', '391')])
    await db.folios.insert_one({**scope, 'id': 'folio', 'balance': 3332})
    await db.folio_charges.insert_many([
        {**scope, 'id': 'spa-charge', 'business_date': day, 'booking_id': 'stay', 'folio_id': 'folio',
         'source_spa_package_id': 'package', 'charge_category': 'spa_package', 'total': 3200, 'amount': 3200, 'currency': 'TRY'},
        {**scope, 'id': 'pos-charge', 'business_date': day, 'booking_id': 'stay', 'folio_id': 'folio',
         'source_pos_order_id': 'order', 'charge_category': 'food', 'currency': 'TRY', 'total': 132, 'amount': 120,
         'vat_amount': 12, 'tax_amount': 0, 'tax_breakdown': {'vat': 12}}])
    await db.spa_dining_package_bookings.insert_one({**scope, 'id': 'package', 'package_id': 'pkg_zen_dine',
        'reservation_id': 'stay', 'charge_to_room': True, 'status': 'confirmed', 'currency': 'TRY',
        'spa_appointment_id': 'appt', 'total_price': 3200})
    await db.spa_appointments.insert_one({**scope, 'id': 'appt', 'package_booking_id': 'package', 'reservation_id': 'stay',
        'package_folio_charge_id': 'spa-charge', 'price': 1920, 'currency': 'TRY'})
    await db.folio_postings.insert_one({**scope, 'reference': 'package', 'source': 'spa_dining_package_module',
        'posting_type': 'CHARGE', 'reservation_id': 'stay', 'folio_id': 'folio', 'folio_charge_id': 'spa-charge',
        'amount': 3200, 'currency': 'TRY'})
    async def approved_tariff(valid_from, spa_gross, spa_rate, dining_rate):
        return await packages.add_package_tariff('pkg_zen_dine', packages.PackageTariffIn(valid_from=valid_from,
            currency='TRY', spa_gross=spa_gross, spa_vat_rate=spa_rate, dining_vat_rate=dining_rate, reference=REF), actor)

    with pytest.raises(bridge.SourceValuationRequired, match='Unknown source tax'):
        await bridge.post_night_audit_daily_to_gl(db, 'hotel', day, run_id='closed')
    assert await db.gl_journal_entries.count_documents({}) == 0
    await approved_tariff('2026-11-16', 2000, 1, 0)
    with pytest.raises(HTTPException, match='satış günü'):
        await review.preview(db, 'hotel', 'closed', 'spa-charge', None, REF)
    original = await approved_tariff('2026-11-01', 1920, 20, 10)
    with pytest.raises(HTTPException, match='kayıtlı tarife'):
        await approved_tariff('2026-11-01', 1920, 0, 0)
    with pytest.raises(HTTPException, match='satış gününün'):
        await review.preview(db, 'hotel', 'closed', 'spa-charge', '0', REF)
    plan, _ = await review.preview(db, 'hotel', 'closed', 'spa-charge', None, REF)
    assert plan['patch']['package_tax']['id'] == original['id']
    assert (plan['net'], plan['vat'], plan['gross']) == (2763.64, 436.36, 3200)
    payload = {'source_id': 'spa-charge', 'reference': REF, 'expected_preview_hash': plan['preview_hash']}
    await db.spa_appointments.update_one({'id': 'appt'}, {'$set': {'price': 2000}})
    with pytest.raises(HTTPException, match='özgün spa'):
        await review.apply(db, 'hotel', 'closed', payload, 'finance')
    await db.spa_appointments.update_one({'id': 'appt'}, {'$set': {'price': 1920}})
    assert (await review.apply(db, 'hotel', 'closed', payload, 'finance'))['status'] == 'applied'
    assert (await review.apply(db, 'hotel', 'closed', payload, 'finance'))['status'] == 'already_applied'
    charge = await db.folio_charges.find_one({'id': 'spa-charge'})
    assert [row['vat_amount'] for row in folio_charge_to_invoice_items(charge)] == [320, 116.36]
    for _ in range(2):
        result = await bridge.post_night_audit_daily_to_gl(db, 'hotel', day, run_id='closed')
        assert result['charge_total'] == 3332 and result['entry']['total_debit'] == result['entry']['total_credit'] == 3332
    entry = result['entry']
    assert {row['account_code']: row.get('credit', 0) for row in entry['lines']} == {'120': 0, '600': 2883.64, '391': 448.36}
    assert await db.gl_journal_entries.count_documents({}) == await db.department_tax_reviews.count_documents({}) == 1
    assert await db.folio_charges.count_documents({}) == 2
    assert (await db.folios.find_one({'id': 'folio'}))['balance'] == 3332
    assert (await db.tenant_settings.find_one(scope))['business_date'] == '2026-11-16'
    assert await db.payments.count_documents({}) == 0
