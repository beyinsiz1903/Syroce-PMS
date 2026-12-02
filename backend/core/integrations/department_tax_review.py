"""Reviewed completion of missing department tax, preserving the gross receivable.

Only an unposted source can be completed. The original row and operator's
explicit inclusive-VAT instruction are sealed in the audit in one transaction.
No receipt, service, fiscal invoice or GL journal is created here.
"""
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from uuid import NAMESPACE_URL, uuid5

from fastapi import HTTPException

from core.audit_chain import append_audit_log, compute_record_hash
from core.booking_atomicity import with_resource_locks
from core.integrations.operational_gl_valuation import digest, minor
from domains.golf.tax import historical_breakdown
from domains.spa.package_tax import active_tariff, package_breakdown
from modules.pms_core.reporting_financials import report_payment_period_match


def tax_plan(source, rate, reference, *, package_tax=None):
    field = {'parking': 'source_transport_booking_id', 'transfer': 'source_transport_booking_id', 'concierge': 'source_concierge_request_id',
             'spa_package': 'source_spa_package_id', 'golf': 'source_golf_booking_id'}.get(source.get('charge_category'))
    if not field or not source.get(field):
        raise HTTPException(409, 'Yalnız desteklenen hizmetin kaynak bağlantısı olan masrafı incelenebilir')
    if source.get('tax_amount') is not None or source.get('vat_amount') is not None or source.get('tax_breakdown'):
        raise HTTPException(409, 'Mevcut vergi kanıtının üzerine yazılamaz')
    gross = minor(source.get('total'))
    if gross <= 0 or minor(source.get('amount')) != gross or source.get('voided') or source.get('deleted') or not source.get('currency'):
        raise HTTPException(409, 'Kaynak tutarı veya durumu değişti')
    if len(reference.strip()) < 10:
        raise HTTPException(422, 'Vergi kararının dayanağını en az 10 karakterle belirtin')
    if source.get('charge_category') in {'spa_package', 'golf'}:
        if rate is not None or not package_tax:
            if source['charge_category'] == 'spa_package':
                raise HTTPException(422, 'Spa ve restoran için satış gününün onaylı paket tarifesi gerekir')
            raise HTTPException(422, 'Saha ve araç için satış gününün onaylı golf tarifesi gerekir')
        net = minor(package_tax['net'])
    else:
        if rate is None:
            raise HTTPException(422, 'Hizmet KDV oranını belirtin')
        rate = Decimal(str(rate))
        if not rate.is_finite() or rate < 0 or rate > 100 or rate != rate.quantize(Decimal('.01')):
            raise HTTPException(422, 'KDV oranı 0–100 arasında ve en fazla iki ondalık olmalı')
        net = int((Decimal(gross) / (1 + rate / 100)).quantize(Decimal('1'), rounding=ROUND_HALF_UP))
    vat = gross - net
    patch = {'amount': net / 100, 'subtotal': net / 100, 'vat_amount': vat / 100,
             'tax_amount': 0, 'tax_breakdown': {'vat': vat / 100, 'accommodation_tax': 0}}
    if package_tax:
        patch['golf_tax' if source['charge_category'] == 'golf' else 'package_tax'] = package_tax
    return {'source_id': source['id'], 'source_hash': digest(source), 'gross': gross / 100,
            'net': net / 100, 'vat': vat / 100, 'currency': source['currency'],
            'vat_rate': str(rate) if rate is not None else None, 'reference': reference.strip(), 'patch': patch}


async def _historical_package_tax(db, tenant, day, source, kw):
    scope = {'tenant_id': tenant}
    pkg = await db.spa_dining_package_bookings.find_one({**scope, 'id': source.get('source_spa_package_id')}, {'_id': 0}, **kw)
    if (not pkg or not pkg.get('charge_to_room') or pkg.get('status') == 'cancelled'
        or pkg.get('reservation_id') != source.get('booking_id') or pkg.get('currency') != source.get('currency')
        or minor(pkg.get('total_price')) != minor(source.get('total'))):
        raise HTTPException(409, 'Spa paket satışı ve folyo masrafı eşleşmiyor')
    appt = await db.spa_appointments.find_one({**scope, 'id': pkg['spa_appointment_id'],
        'package_booking_id': pkg['id'], 'package_folio_charge_id': source['id']}, {'_id': 0}, **kw)
    posting = await db.folio_postings.find_one({**scope, 'reference': pkg['id'], 'source': 'spa_dining_package_module',
        'posting_type': 'CHARGE', 'reservation_id': source['booking_id'], 'folio_charge_id': source['id']}, {'_id': 0}, **kw)
    if (not appt or appt.get('currency') != source['currency'] or appt.get('reservation_id') != source['booking_id']
        or not posting or posting.get('currency') != source['currency'] or minor(posting.get('amount')) != minor(source['total'])
        or posting.get('folio_id') not in {source['folio_id'], source.get('routing_source_folio_id') or source['folio_id']}):
        raise HTTPException(409, 'Paket, spa randevusu ve oda hesabı kaydı eşleşmiyor')
    folio = await db.folios.find_one({**scope, 'id': source['folio_id']}, {'invoice_id': 1}, **kw)
    if not folio or folio.get('invoice_id'):
        raise HTTPException(409, 'Faturalanmış veya eksik bir hesapta kaynak vergi incelemesi yapılamaz')
    tariff = await active_tariff(db, tenant, {'id': pkg['package_id'], 'price': pkg['total_price']}, source['currency'], day, **kw)
    if not tariff:
        raise HTTPException(409, 'Spa ve Restoran Paketleri ekranında satış günü için belgeli KDV tarifesini tanımlayın')
    spa, dining = tariff['lines']
    if (spa['department'] != 'spa' or dining['department'] != 'dining' or
        minor(appt.get('price')) != minor(spa['gross'])):
        raise HTTPException(409, 'Tarife dağılımı özgün spa randevusu bedeliyle eşleşmiyor')
    expected = package_breakdown(source['total'], appt['price'], spa['vat_rate'], dining['vat_rate'])
    if any(tariff.get(key) != value for key, value in expected.items()):
        raise HTTPException(409, 'Paket tarifesi bileşen toplamlarıyla uyuşmuyor')
    return tariff, {'package': pkg, 'appointment': appt, 'posting': posting, 'tariff': tariff}


async def preview(db, tenant, run_id, source_id, rate, reference, session=None):
    kw = {'session': session} if session is not None else {}
    open_day = run_id.startswith("open:")
    if open_day:
        day = run_id.removeprefix("open:")
        run = await db.tenant_settings.find_one({"tenant_id": tenant, "business_date": day}, {"business_date": 1}, **kw)
        closing = await db.night_audit_runs.find_one({"tenant_id": tenant, "business_date": day,
            "status": {"$in": ["running", "completed", "completed_with_exceptions"]}}, {"id": 1}, **kw)
        if not run or closing:
            raise HTTPException(409, "İş günü açık olmalı ve kapanış başlamamış olmalı")
    else:
        run = await db.night_audit_runs.find_one({'tenant_id': tenant, 'id': run_id, 'status': 'completed'}, {'_id': 0}, **kw)
    if not run:
        raise HTTPException(404, 'Tamamlanmış iş günü bulunamadı')
    period = await db.gl_periods.find_one({'tenant_id': tenant, 'start_date': {'$lte': run['business_date']},
        'end_date': {'$gte': run['business_date']}}, **kw)
    if period and period.get('status') != 'open':
        raise HTTPException(409, 'Kapalı mali dönemin kaynak vergisi değiştirilemez')
    # Use the same source-day membership as GL, including legacy date fields.
    source = await db.folio_charges.find_one({'tenant_id': tenant, 'id': source_id,
        **report_payment_period_match(run['business_date'], run['business_date'], date_fields=('date', 'charge_date', 'posted_at', 'created_at'))}, {'_id': 0}, **kw)
    if not source:
        raise HTTPException(404, 'Bu iş gününe ait kaynak bulunamadı')
    if await db.gl_journal_entries.find_one({'tenant_id': tenant, 'status': 'posted',
            '$or': [{'source_manifest.sources.id': source_id}, {'source_ref': run_id}]}, **kw):
        raise HTTPException(409, 'Muhasebeleşmiş kaynak için bağlı mali düzeltme gerekir')
    category = source.get('charge_category')
    package_tax = None
    if open_day and category != 'golf':
        raise HTTPException(409, 'Açık günde yalnız doğrulanmış golf masrafı incelenebilir')
    if category == 'golf':
        package_tax, linked = await historical_breakdown(db, tenant, run['business_date'], source, session)
    elif category == 'spa_package':
        package_tax, linked = await _historical_package_tax(db, tenant, run['business_date'], source, kw)
    elif category == 'concierge':
        linked = await db.concierge_requests.find_one({'tenant_id': tenant, '_id': source.get('source_concierge_request_id')}, **kw)
        if (not linked or linked.get('status') != 'completed' or linked.get('booking_id') != source.get('booking_id')
            or (linked.get('folio_id') and linked['folio_id'] != source.get('folio_id')) or linked.get('folio_charge_id') != source['id']
            or linked.get('currency') != source.get('currency') or minor(linked.get('amount')) != minor(source.get('total'))):
            raise HTTPException(409, 'Concierge kaynağı ve folyo masrafı eşleşmiyor')
    else:
        linked = await db.transport_bookings.find_one({'tenant_id': tenant, 'id': source.get('source_transport_booking_id')}, {'_id': 0}, **kw)
        if (not linked or linked.get('kind') != ('transfer_vehicle' if category == 'transfer' else 'parking_spot') or linked.get('status') == 'cancelled'
            or linked.get('currency') != source.get('currency') or minor(linked.get('total')) != minor(source.get('total'))
            or (linked.get('booking_id') and linked['booking_id'] != source.get('booking_id'))):
            raise HTTPException(409, 'Transfer/otopark kaynağı ve folyo masrafı eşleşmiyor')
    plan = tax_plan(source, rate, reference, package_tax=package_tax)
    plan.update(run_id=run_id, business_date=run['business_date'], linked_source_hash=digest(linked))
    plan['preview_hash'] = digest(plan)
    return plan, source


async def apply(db, tenant, run_id, payload, actor):
    key = str(uuid5(NAMESPACE_URL, f"department-tax:{tenant}:{payload['expected_preview_hash']}"))

    async def commit(session):
        if session is None:
            raise HTTPException(409, 'Vergi incelemesi atomik işlem gerektirir')
        kw = {'session': session}
        old = await db.department_tax_reviews.find_one({'tenant_id': tenant, 'id': key}, **kw)
        if old:
            current = await db.folio_charges.find_one({'tenant_id': tenant, 'id': old['source_id']}, {'_id': 0}, **kw)
            audit = await db.audit_logs.find_one({'tenant_id': tenant, 'id': key}, {'_id': 0}, **kw)
            sealed = bool(audit and audit.get('seq') and audit.get('record_hash') == old.get('audit_hash')
                and compute_record_hash(audit, audit['seq'], audit.get('prev_hash', '')) == old['audit_hash'])
            if not sealed or old.get('run_id') != run_id or old['request'] != payload or digest(current) != old['after_hash']:
                raise HTTPException(409, 'Önceki inceleme veya kaynak değişti')
            return {'status': 'already_applied', 'review_id': key}
        plan, source = await preview(db, tenant, run_id, payload['source_id'], payload.get('vat_rate'), payload['reference'], session)
        if plan['preview_hash'] != payload['expected_preview_hash']:
            raise HTTPException(409, 'Kaynak değişti; yeniden önizleyin')
        if run_id.startswith("open:"):
            lock = await db.tenant_settings.update_one({"tenant_id": tenant, "business_date": plan["business_date"]},
                {"$inc": {"department_post_revision": 1}}, **kw)
            if lock.matched_count != 1:
                raise HTTPException(409, "İş günü değişti; vergi ayrımı kaydedilmedi")
        after = {**source, **plan['patch'], 'tax_review_id': key}
        changed = await db.folio_charges.update_one({'tenant_id': tenant, 'id': source['id'], 'tax_amount': None},
            {'$set': {**plan['patch'], 'tax_review_id': key}}, **kw)
        if changed.modified_count != 1:
            raise HTTPException(409, 'Kaynak eşzamanlı değişti')
        audit = await append_audit_log(db, {'id': key, 'tenant_id': tenant, 'user_id': actor,
            'action': 'department_tax_reviewed', 'entity_type': 'folio_charge', 'entity_id': source['id'],
            'timestamp': datetime.now(UTC).isoformat(), 'before_snapshot': source, 'after_snapshot': after,
            'metadata': {'plan': plan, 'gross_receivable_changed': False, 'receipts_created': 0}}, session=session, require_chain=True)
        await db.department_tax_reviews.insert_one({'id': key, 'tenant_id': tenant, 'source_id': source['id'],
            'run_id': run_id, 'audit_hash': audit['record_hash'], 'request': payload, 'before_hash': digest(source), 'after_hash': digest(after)}, **kw)
        return {'status': 'applied', 'review_id': key}

    result = await with_resource_locks(client=db.client, db=db, tenant_id=tenant, locks_collection='folio_locks',
        resources=[('department_tax', payload['source_id'])], callback=commit)
    from core.report_cache import invalidate_financial_report_caches
    invalidate_financial_report_caches(tenant)
    return result
