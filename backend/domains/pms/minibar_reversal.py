"""Cancel a minibar consumption without changing its original accounting evidence."""
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from uuid import NAMESPACE_URL, uuid5

from core.booking_atomicity import with_resource_locks
from core.booking_payment_state import refresh_booking_payment_state
from core.business_date_service import stamp_open_business_date
from core.report_cache import invalidate_financial_report_caches
from domains.pms.minibar_stock import BACKENDS, DONE, ensure_stock_indexes, stock_view
from modules.pms_core.receivable_reporting import folio_snapshots
from shared_kernel.atomic_workflow import SessionDatabase
from shared_kernel.audit_helper import audit_log
from shared_kernel.minibar import reversal_error

CHARGE_EVIDENCE_ERROR = 'chargeEvidence'
STOCK_EVIDENCE_ERROR = 'stockEvidence'
MONEY_FIELDS = ('amount', 'subtotal', 'vat_amount', 'total')


def _decimal(value, message):
    try:
        number = Decimal(str(value))
        if number.is_finite():
            return number
    except (InvalidOperation, ValueError):
        pass
    raise reversal_error(message)


async def _cancel_folio_charges(db, tenant_id, source, actor, stamp, session):
    log_id, booking_id, currency = source['id'], source['booking_id'], source['currency']
    scope = {'tenant_id': tenant_id, 'source_minibar_log_id': log_id}
    charges = await db.folio_charges.find(scope, session=session).to_list(51)
    lines = {line['line_no']: line for line in source.get('lines', []) if 'line_no' in line}
    if (not lines or len(lines) != len(source['lines']) or len(charges) != len(lines)
            or {charge.get('id') for charge in charges} != set(source.get('charge_ids') or [])
            or {charge.get('line_no') for charge in charges} != set(lines)
            or any(charge.get('voided') or charge.get('currency') != currency
                   or charge.get('booking_id') != booking_id or not charge.get('folio_id')
                   for charge in charges)):
        raise reversal_error(CHARGE_EVIDENCE_ERROR)
    affected = {charge['folio_id'] for charge in charges}
    folios = await db.folios.find({'tenant_id': tenant_id, 'id': {'$in': list(affected)}},
        session=session).to_list(51)
    if len(folios) != len(affected) or any(
        folio.get('status') != 'open' or folio.get('booking_id') != booking_id
        or (folio.get('currency') or currency) != currency or folio.get('invoice_id') for folio in folios
    ):
        raise reversal_error('openFolio')
    invoice = await db.invoices.find_one({'tenant_id': tenant_id,
        '$or': [{'booking_id': booking_id}, {'folio_id': {'$in': list(affected)}},
                {'folio_ids': {'$in': list(affected)}}],
        'voided': {'$ne': True}, 'status': {'$nin': ['cancelled', 'canceled', 'void', 'voided']}},
        {'_id': 1}, session=session)
    if invoice:
        raise reversal_error('invoiced')
    balances = await folio_snapshots(db, tenant_id, folios, fallback_currency=currency, session=session)
    credits = []
    total = Decimal(0)
    for charge in charges:
        line = lines[charge['line_no']]
        values = {key: _decimal(charge.get(key), CHARGE_EVIDENCE_ERROR) for key in MONEY_FIELDS}
        amount, subtotal, vat, gross = (values[key] for key in MONEY_FIELDS)
        if (min(values.values()) < 0 or amount != subtotal or amount + vat != gross
                or any(values[key] != _decimal(line.get(key), CHARGE_EVIDENCE_ERROR)
                       for key in ('amount', 'vat_amount', 'total'))
                or _decimal((charge.get('tax_breakdown') or {}).get('vat'), CHARGE_EVIDENCE_ERROR) != vat
                or charge.get('tax_amount') or charge.get('discount_amount')):
            raise reversal_error(CHARGE_EVIDENCE_ERROR)
        total += gross
        credit_id = str(uuid5(NAMESPACE_URL, f'minibar-reversal:{tenant_id}:{charge["id"]}'))
        credits.append({
            '_id': credit_id, 'id': credit_id, 'tenant_id': tenant_id, 'booking_id': booking_id,
            'folio_id': charge['folio_id'], 'guest_id': charge.get('guest_id'),
            'charge_type': 'minibar', 'charge_category': 'minibar',
            'description': f'Minibar iptali - {line.get("item_name") or "Ürün"}',
            **{key: float(-value) for key, value in values.items()},
            'tax_breakdown': {'vat': float(-vat)}, 'discount_amount': 0, 'tax_amount': 0,
            'currency': currency, 'voided': False, 'date': stamp['created_at'], 'posted_at': stamp['created_at'],
            'created_at': stamp['created_at'], 'business_date': stamp['business_date'], 'posted_by': actor,
            'source_minibar_reversal_id': log_id, 'reverses_charge_id': charge['id'], 'line_no': charge['line_no'],
        })
    if total != _decimal(source['total'], CHARGE_EVIDENCE_ERROR):
        raise reversal_error(CHARGE_EVIDENCE_ERROR)

    for folio_id, snap in balances.items():
        original = sum(_decimal(row['total'], CHARGE_EVIDENCE_ERROR)
                       for row in charges if row['folio_id'] == folio_id)
        net = snap['balance_by_currency']
        charge_ids = {row['id'] for row in charges if row['folio_id'] == folio_id}
        if (any(code != currency and amount for code, amount in net.items())
                or _decimal(net.get(currency, 0), CHARGE_EVIDENCE_ERROR) < original
                or any(payment.get('amount', 0) > 0 and charge_ids.intersection(payment.get('charge_ids') or [])
                       for payment in snap['payments'])):
            raise reversal_error('balance')
    for credit in credits:
        original = await db.folio_charges.update_one(
            {**scope, 'id': credit['reverses_charge_id'], 'folio_id': credit['folio_id'],
             'voided': {'$ne': True}, 'minibar_credit_charge_id': {'$exists': False}},
            {'$set': {'minibar_credit_charge_id': credit['id']}}, session=session)
        if not original.matched_count:
            raise reversal_error(CHARGE_EVIDENCE_ERROR)
    await db.folio_charges.insert_many(credits, session=session)
    balances = await folio_snapshots(db, tenant_id, folios, fallback_currency=currency, session=session)
    for folio_id, snap in balances.items():
        await db.folios.update_one({'tenant_id': tenant_id, 'id': folio_id, 'status': 'open'},
            {'$set': {'balance': snap['balance_by_currency'].get(currency, 0)}}, session=session)
    if await refresh_booking_payment_state(db, tenant_id, booking_id, session=session, strict=True) is None:
        raise reversal_error('missingBooking')
    return [row['id'] for row in credits]


async def _return_stock(db, tenant_id, source, actor, reason, stamp, session):
    scope = {'tenant_id': tenant_id, 'source_minibar_log_id': source['id']}
    jobs = stock_view(source)
    snapshots = {line.get('line_no', number): (line['item_id'], line['quantity'])
                 for number, line in enumerate(source.get('lines', []))}
    if (not jobs or len(jobs) != len(snapshots)
            or {job['line_no']: (job['item_id'], job['quantity']) for job in jobs} != snapshots):
        raise reversal_error(STOCK_EVIDENCE_ERROR)
    if source.get('stock_jobs') is None and any(job.get('inventory_product_id') for job in jobs):
        raise reversal_error(STOCK_EVIDENCE_ERROR)
    original_movements = {}
    for backend, (_, collection) in BACKENDS.items():
        async for movement in db[collection].find(scope, session=session):
            line_no = movement.get('line_no')
            if line_no in original_movements:
                raise reversal_error(STOCK_EVIDENCE_ERROR)
            original_movements[line_no] = (backend, movement)
    for job in jobs:
        line_no = job['line_no']
        prior = original_movements.pop(line_no, None)
        if not prior:
            if job['status'] in DONE or job.get('movement_id'):
                raise reversal_error(STOCK_EVIDENCE_ERROR)
            job.update(status='cancelled', retryable=False)
            continue
        backend, movement = prior
        product_key = 'item_id' if backend == 'accounting' else 'product_id'
        unit_key = 'unit' if backend == 'accounting' else 'unit_of_measure'
        quantity = _decimal(job['quantity'], STOCK_EVIDENCE_ERROR)
        expected = quantity if backend == 'accounting' else -quantity
        if (backend != job.get('inventory_source') or movement.get(product_key) != job.get('inventory_product_id')
                or movement.get('id') != job.get('movement_id') or job['status'] not in DONE
                or movement.get('movement_type') != 'out' or quantity <= 0
                or _decimal(movement.get('quantity'), STOCK_EVIDENCE_ERROR) != expected):
            raise reversal_error(STOCK_EVIDENCE_ERROR)
        products, movements = (db[name] for name in BACKENDS[backend])
        query = {'tenant_id': tenant_id, 'id': movement[product_key]}
        product = await products.find_one(query, session=session)
        unit_fallback = 'pcs' if backend == 'legacy' else None
        if not product or product.get(unit_key, unit_fallback) != movement.get(unit_key):
            raise reversal_error('stockUnit')
        available = _decimal(product.get('quantity'), STOCK_EVIDENCE_ERROR)
        if available < 0:
            raise reversal_error(STOCK_EVIDENCE_ERROR)
        remaining = float(available + quantity)
        update = await products.update_one({**query, 'quantity': product['quantity']},
            {'$set': {'quantity': remaining, 'last_updated': stamp['created_at'], 'last_updated_by': actor}}, session=session)
        if not update.matched_count:
            raise reversal_error('stockChanged')
        movement_id = str(uuid5(NAMESPACE_URL, f'minibar-stock-return:{tenant_id}:{movement["id"]}'))
        fields = (product_key, unit_key, 'item_name', 'product_name', 'unit_cost', 'total_cost')
        await movements.insert_one({
            **{key: movement[key] for key in fields if key in movement},
            **stamp, '_id': movement_id, 'id': movement_id, 'tenant_id': tenant_id,
            'movement_type': 'in', 'quantity': float(quantity), 'previous_quantity': float(available),
            'new_quantity': remaining, 'reason': 'minibar_reversal', 'notes': reason, 'reference': source['id'],
            'source_minibar_reversal_id': source['id'], 'original_movement_id': movement['id'], 'line_no': line_no,
            'booking_id': source['booking_id'], 'created_by': actor, 'performed_by': actor, 'timestamp': stamp['created_at'],
        }, session=session)
        job.update(status='returned', return_movement_id=movement_id, retryable=False)
    if original_movements:
        raise reversal_error(STOCK_EVIDENCE_ERROR)
    return jobs


async def reverse_consumption(db, tenant_id, consumption_id, actor, payload):
    reason = payload.reason.strip()
    if len(reason) < 5:
        raise reversal_error('reason')
    await ensure_stock_indexes(db)
    await db.minibar_locks.create_index([('tenant_id', 1), ('kind', 1), ('resource_id', 1)], unique=True)

    async def commit(session):
        query = {'tenant_id': tenant_id, 'id': consumption_id}
        source = await db.minibar_consumptions.find_one(query, session=session)
        if not source:
            raise reversal_error('notFound')
        if (source.get('currency') != payload.currency
                or _decimal(source.get('total'), CHARGE_EVIDENCE_ERROR) != payload.expected_total):
            raise reversal_error('stale')
        if source.get('status') == 'reversed':
            return {**source['reversal'], 'replayed': True}
        if source.get('status') not in {'posted', 'late_charge'} or not source.get('booking_id'):
            raise reversal_error('ineligible')
        stamp = {'created_at': datetime.now(UTC).isoformat()}
        day = await stamp_open_business_date(SessionDatabase(db, session), tenant_id, stamp)
        day_guard = await db.tenant_settings.update_one({'tenant_id': tenant_id, 'business_date': day},
            {'$inc': {'minibar_reversal_revision': 1}}, session=session)
        if not day_guard.matched_count:
            raise reversal_error('dayChanged')
        credit_ids = []
        if source['status'] == 'posted':
            credit_ids = await _cancel_folio_charges(db, tenant_id, source, actor, stamp, session)
        else:
            if await db.folio_charges.find_one({'tenant_id': tenant_id, 'source_minibar_log_id': consumption_id},
                    {'_id': 1}, session=session):
                raise reversal_error(CHARGE_EVIDENCE_ERROR)
            late = await db.minibar_late_charges.update_one(
                {'tenant_id': tenant_id, 'source_minibar_log_id': consumption_id, 'status': 'pending_review'},
                {'$set': {'status': 'cancelled', 'updated_at': stamp['created_at']}}, session=session)
            if not late.matched_count:
                raise reversal_error('noPendingCharge')
        jobs = await _return_stock(db, tenant_id, source, actor, reason, stamp, session)
        reversal = {**stamp, 'reason': reason, 'actor_id': actor, 'credit_charge_ids': credit_ids,
            'stock_return_ids': [job['return_movement_id'] for job in jobs if job.get('return_movement_id')]}
        await db.minibar_consumptions.update_one(query, {'$set': {'status': 'reversed', 'stock_jobs': jobs,
            'reversal': reversal}}, session=session)
        await audit_log(tenant_id=tenant_id, actor_id=actor, entity_type='reservation', entity_id=source['booking_id'],
            action='minibar_reversed', metadata={**reversal, 'source_minibar_log_id': consumption_id,
                'original_charge_ids': source.get('charge_ids', []), 'amount': source['total'],
                'currency': source['currency']}, session=session, require_chain=True)
        return {**reversal, 'replayed': False}

    result = await with_resource_locks(client=db.client, db=db, tenant_id=tenant_id, locks_collection='minibar_locks',
        resources=[('consumption', consumption_id), ('stock_consumption', consumption_id)], callback=commit)
    invalidate_financial_report_caches(tenant_id)
    return result
