"""Actual LOCAL Mongo transactions, canonical folio debt and audit rows."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException

from domains.spa import router as spa
from domains.spa.folio import amounts
from modules.pms_core.receivable_reporting import folio_snapshots
from shared_kernel import audit_helper
from tests.test_pos_final_consistency_replica import db  # noqa: F401


def user():
    return SimpleNamespace(id='manager', tenant_id='t', name='Ayşe Kaya', role='admin', is_super_admin=False)


@pytest_asyncio.fixture
async def wired(db, monkeypatch):  # noqa: F811
    # Fixed calendar dates below; the past-start rule has its own unit test.
    monkeypatch.setattr(spa, '_ensure_not_past', lambda start: None)
    for name in ('spa_locks', 'spa_appointments', 'folio_charges', 'folio_postings', 'folios', 'bookings',
                 'payments', 'audit_logs', 'audit_chain_state'):
        await db.create_collection(name)
    await db.tenant_settings.update_one({'tenant_id': 't'}, {'$set': {'business_date': '2026-10-25'}})
    await db.bookings.insert_one({'id': 'b', 'tenant_id': 't', 'status': 'checked_in', 'currency': 'TRY'})
    await db.folios.insert_one({'id': 'actual-folio', 'booking_id': 'b', 'tenant_id': 't', 'status': 'open', 'currency': 'TRY', 'balance': 0})
    await db.spa_appointments.insert_one({'id': 'a', 'tenant_id': 't', 'status': 'scheduled', 'reservation_id': 'b',
        'charge_to_room': True, 'price': 1500, 'tax_rate': .2, 'currency': 'TRY', 'service_name': 'İsveç Masajı',
        'notes': 'Misafir talebi; oda hesabına aktarım'})
    monkeypatch.setattr(spa, 'get_system_db', lambda: db)
    monkeypatch.setattr(audit_helper, 'db', db)
    monkeypatch.setattr('core.audit_chain._system_db', lambda: db)
    monkeypatch.setattr(spa, '_publish_posting', AsyncMock())
    return db


async def complete():
    return await spa.change_status('a', spa.StatusUpdate(status='completed'), current_user=user())


@pytest_asyncio.fixture
async def scheduled(wired, monkeypatch):
    monkeypatch.setattr(spa, '_indexes_ready', False)
    await wired.spa_therapists.insert_many([
        {'id': 't1', 'tenant_id': 't', 'active': True},
        {'id': 't2', 'tenant_id': 't', 'active': True, 'specialties': ['massage']},
        {'id': 'outside', 'tenant_id': 'other', 'active': True},
    ])
    await wired.spa_appointments.update_one({'id': 'a'}, {'$set': {
        'starts_at': '2026-11-08T10:00:00+03:00', 'ends_at': '2026-11-08T11:00:00+03:00',
        'therapist_id': 't1', 'room_id': 'r1', 'service_category': 'massage', 'folio_id': 'actual-folio',
    }})
    return wired


async def test_reschedule_preserves_appointment_and_existing_folio(scheduled):
    scope = {'id': 'a', 'tenant_id': 't'}
    before = await scheduled.spa_appointments.find_one(scope)
    app = FastAPI()
    app.include_router(spa.router)
    app.dependency_overrides[spa.get_current_user] = user
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.patch('/api/spa/appointments/a/schedule', json={
            'starts_at': '2026-11-08T14:30:00+03:00', 'therapist_id': 't2',
        })
    assert response.status_code == 200
    moved = response.json()

    assert moved['id'] == 'a' and moved['therapist_id'] == 't2'
    assert moved['starts_at'] == '2026-11-08T11:30:00Z'
    assert moved['ends_at'] == '2026-11-08T12:30:00Z'
    changed = {'starts_at', 'ends_at', 'therapist_id', 'updated_at'}
    after = await scheduled.spa_appointments.find_one(scope)
    assert {key: value for key, value in after.items() if key not in changed} == {
        key: value for key, value in before.items() if key not in changed
    }
    assert await scheduled.spa_appointments.count_documents({}) == 1
    assert await scheduled.folio_charges.count_documents({}) == 0

    # A therapist-only change overlaps the appointment itself and keeps the exact timestamps.
    await spa.reschedule_appointment('a', spa.AppointmentScheduleUpdate(therapist_id='t1'), current_user=user())
    result = await scheduled.spa_appointments.find_one(scope)
    assert result['starts_at'] == after['starts_at'] and result['ends_at'] == after['ends_at']
    assert result['therapist_id'] == 't1'
    assert await scheduled.audit_logs.count_documents({'action': 'spa_appointment_rescheduled', 'entity_id': 'a'}) == 2


@pytest.mark.parametrize(('resource', 'expected'), [
    ({'therapist_id': 't2', 'room_id': 'r2'}, 'Terapist çakışması'),
    ({'therapist_id': 't1', 'room_id': 'r1'}, 'Oda çakışması'),
])
async def test_reschedule_checks_therapist_and_room_and_keeps_old_slot(scheduled, resource, expected):
    await scheduled.spa_appointments.insert_one({
        'id': 'b', 'tenant_id': 't', 'status': 'scheduled', 'guest_name': 'Test',
        'starts_at': '2026-11-08T14:00:00+03:00', 'ends_at': '2026-11-08T15:00:00+03:00', **resource,
    })
    before = await scheduled.spa_appointments.find_one({'id': 'a'})
    with pytest.raises(HTTPException) as error:
        await spa.reschedule_appointment('a', spa.AppointmentScheduleUpdate(
            starts_at='2026-11-08T14:30:00+03:00', therapist_id='t2'), current_user=user())
    assert error.value.status_code == 409 and expected in error.value.detail
    assert await scheduled.spa_appointments.find_one({'id': 'a'}) == before


async def test_reschedule_rejects_other_tenant_therapist_and_started_appointment(scheduled):
    with pytest.raises(HTTPException) as therapist_error:
        await spa.reschedule_appointment('a', spa.AppointmentScheduleUpdate(therapist_id='outside'), current_user=user())
    assert therapist_error.value.status_code == 422

    await scheduled.spa_appointments.update_one({'id': 'a'}, {'$set': {'status': 'in_progress'}})
    with pytest.raises(HTTPException) as status_error:
        await spa.reschedule_appointment('a', spa.AppointmentScheduleUpdate(therapist_id='t2'), current_user=user())
    assert status_error.value.status_code == 409


async def test_concurrent_reschedules_cannot_claim_same_therapist_slot(scheduled):
    original = await scheduled.spa_appointments.find_one({'id': 'a'}, {'_id': 0})
    await scheduled.spa_appointments.insert_one({
        **original, 'id': 'c', 'room_id': 'r2',
        'starts_at': '2026-11-08T12:00:00+03:00', 'ends_at': '2026-11-08T13:00:00+03:00',
    })
    request = spa.AppointmentScheduleUpdate(starts_at='2026-11-08T14:30:00+03:00', therapist_id='t2')
    results = await asyncio.gather(*(spa.reschedule_appointment(
        appt_id, request, current_user=user()) for appt_id in ('a', 'c')), return_exceptions=True)
    [error] = [result for result in results if not isinstance(result, dict)]
    assert isinstance(error, HTTPException) and error.status_code == 409
    assert await scheduled.spa_appointments.count_documents({'therapist_id': 't2'}) == 1


async def test_completion_is_actual_receivable_with_known_vat_and_real_folio_identity(wired):
    assert (await complete())['status'] == 'completed'
    charge = await wired.folio_charges.find_one({'tenant_id': 't'})
    assert charge['booking_id'] == 'b' and charge['folio_id'] == 'actual-folio'
    assert charge['amount'] == 1250 and charge['vat_amount'] == 250 and charge['total'] == 1500
    assert charge['tax_breakdown'] == {'vat': 250} and charge['tax_amount'] == 0
    assert charge['business_date'] == '2026-10-25' and charge['charge_category'] == 'spa'
    folio = await wired.folios.find_one({'id': 'actual-folio'})
    snap = (await folio_snapshots(wired, 't', [folio], fallback_currency='TRY'))['actual-folio']
    assert folio['balance'] == snap['balance_by_currency']['TRY'] == 1500
    booking = await wired.bookings.find_one({'id': 'b'})
    assert booking['balance'] == 1500 and booking['payment_status'] == 'pending'
    posting = await wired.folio_postings.find_one({'tenant_id': 't'})
    assert posting['folio_charge_id'] == charge['id'] and posting['folio_id'] == folio['id']
    audit = await wired.audit_logs.find_one({'action': 'spa_charge_posted'})
    assert audit['actor_id'] == 'manager' and audit['entity_id'] == 'b' and audit.get('record_hash')
    assert audit['metadata']['total'] == 1500 and audit['metadata']['currency'] == 'TRY'
    assert audit['metadata']['reason'] == 'Misafir talebi; oda hesabına aktarım'


async def test_concurrent_completion_and_source_replay_cannot_double_debt(wired):
    results = await asyncio.gather(complete(), complete(), return_exceptions=True)
    assert sum(isinstance(result, dict) for result in results) == 1
    assert all(isinstance(result, dict) or isinstance(result, HTTPException) and result.status_code == 409 for result in results)
    appt = await wired.spa_appointments.find_one({'id': 'a'})
    assert (await spa._post_to_folio('t', appt, actor_id='manager', actor_name='Ayşe Kaya'))['replayed']
    assert await wired.folio_charges.count_documents({}) == await wired.folio_postings.count_documents({}) == 1
    assert await wired.audit_logs.count_documents({'action': 'spa_charge_posted'}) == 1
    altered = deepcopy(appt)
    altered['price'] = 1600
    with pytest.raises(HTTPException) as error:
        await spa._post_to_folio('t', altered, actor_id='manager', actor_name='Ayşe Kaya')
    assert error.value.status_code == 409


@pytest.mark.parametrize('change,code', [({'status': 'checked_out'}, 409), ({'tenant_id': 'other'}, 404), ({'currency': 'EUR'}, 409)])
async def test_invalid_reservation_cannot_be_charged_or_completed(wired, change, code):
    await wired.bookings.update_one({'id': 'b'}, {'$set': change})
    with pytest.raises(HTTPException) as error:
        await complete()
    assert error.value.status_code == code
    assert not await wired.folio_charges.count_documents({}) and not await wired.folio_postings.count_documents({})
    assert (await wired.spa_appointments.find_one({'id': 'a'}))['status'] == 'scheduled'


async def test_full_comp_keeps_original_price_without_creating_guest_debt(wired):
    await wired.bookings.update_one({'id': 'b'}, {'$set': {'is_complimentary': True, 'complimentary_scope': 'full'}})
    await complete()
    charge = await wired.folio_charges.find_one({})
    assert charge['total'] == charge['amount'] == charge['vat_amount'] == 0
    assert charge['complimentary_original_amount'] == 1500 and charge['tax_breakdown'] == {'vat': 0}
    assert (await wired.folios.find_one({}))['balance'] == 0


async def test_posting_or_audit_failure_rolls_back_charge_and_completion(wired, monkeypatch):
    from domains.spa import folio

    monkeypatch.setattr(folio, 'audit_log', AsyncMock(side_effect=RuntimeError('audit write unavailable')))
    with pytest.raises(RuntimeError, match='audit write'):
        await complete()
    assert not await wired.folio_charges.count_documents({}) and not await wired.folio_postings.count_documents({})
    assert (await wired.folios.find_one({}))['balance'] == 0
    assert (await wired.spa_appointments.find_one({}))['status'] == 'scheduled'


async def test_multiple_folio_windows_require_explicit_selection(wired):
    await wired.folios.insert_one({'id': 'company-folio', 'booking_id': 'b', 'tenant_id': 't', 'status': 'open', 'currency': 'TRY'})
    with pytest.raises(HTTPException) as error:
        await complete()
    assert error.value.status_code == 409
    await wired.spa_appointments.update_one({'id': 'a'}, {'$set': {'folio_id': 'actual-folio'}})
    await complete()
    assert (await wired.folio_charges.find_one({}))['folio_id'] == 'actual-folio'


def test_missing_vat_is_not_fabricated_as_tax_free():
    with pytest.raises(HTTPException) as error:
        amounts({'price': 1500})
    assert error.value.status_code == 409


async def test_reservation_projection_failure_rolls_back_charge_and_completion(wired, monkeypatch):
    from domains.spa import folio

    monkeypatch.setattr(folio, 'refresh_booking_payment_state', AsyncMock(side_effect=RuntimeError('projection unavailable')))
    with pytest.raises(RuntimeError, match='projection unavailable'):
        await complete()
    assert not await wired.folio_charges.count_documents({}) and not await wired.folio_postings.count_documents({})
    assert (await wired.folios.find_one({}))['balance'] == 0
    assert (await wired.spa_appointments.find_one({}))['status'] == 'scheduled'


async def test_completed_appointment_cannot_be_deleted_and_disappear_from_revenue(wired):
    await wired.spa_appointments.update_one({'id': 'a'}, {'$set': {'starts_at': '2026-10-25T10:00:00Z'}})
    await complete()
    before = await spa.daily_summary('2026-10-25', user())
    assert before['revenue_by_currency'] == {'TRY': 1500}
    with pytest.raises(HTTPException) as error:
        await spa.delete_appointment('a', current_user=user())
    assert error.value.status_code == 409
    assert (await wired.spa_appointments.find_one({'id': 'a'}))['status'] == 'completed'
    assert await wired.folio_charges.count_documents({'source_spa_appointment_id': 'a'}) == 1
    assert await spa.daily_summary('2026-10-25', user()) == before


@pytest.mark.parametrize('collection,source', [
    ('folio_charges', {'source_spa_appointment_id': 'a', 'voided': True}),
    ('folio_postings', {'source': 'spa_module', 'reference': 'a'}),
])
async def test_legacy_source_reference_prevents_deletion_even_with_stale_status(wired, collection, source):
    await wired[collection].insert_one({'id': 'legacy', 'tenant_id': 't', **source})
    with pytest.raises(HTTPException) as error:
        await spa.delete_appointment('a', current_user=user())
    assert error.value.status_code == 409
    assert await wired.spa_appointments.count_documents({'id': 'a'}) == 1


@pytest.mark.parametrize('status', ['in_progress', 'completed'])
async def test_started_or_completed_unposted_service_is_preserved(wired, status):
    await wired.spa_appointments.update_one({'id': 'a'}, {'$set': {'status': status, 'charge_to_room': False}})
    with pytest.raises(HTTPException) as error:
        await spa.delete_appointment('a', current_user=user())
    assert error.value.status_code == 409


@pytest.mark.parametrize('status', ['scheduled', 'cancelled', 'no_show'])
async def test_unposted_unstarted_appointment_can_be_deleted_with_audit(wired, status):
    await wired.spa_appointments.update_one({'id': 'a'}, {'$set': {'status': status}})
    assert await spa.delete_appointment('a', current_user=user()) == {'ok': True}
    assert await wired.spa_appointments.count_documents({'id': 'a'}) == 0
    audit = await wired.audit_logs.find_one({'action': 'spa_appointment_deleted'})
    assert audit['actor_id'] == 'manager' and audit['entity_id'] == 'a' and audit['record_hash']
    assert audit['metadata']['from_status'] == status


async def test_appointment_deletion_remains_tenant_and_role_scoped(wired):
    foreign = SimpleNamespace(**{**vars(user()), 'tenant_id': 'other'})
    with pytest.raises(HTTPException) as error:
        await spa.delete_appointment('a', current_user=foreign)
    assert error.value.status_code == 404
    denied = SimpleNamespace(**{**vars(user()), 'role': 'housekeeping'})
    with pytest.raises(HTTPException) as error:
        await spa.delete_appointment('a', current_user=denied)
    assert error.value.status_code == 403
    assert await wired.spa_appointments.count_documents({'id': 'a'}) == 1


async def test_delete_audit_failure_rolls_back_the_source(wired, monkeypatch):
    monkeypatch.setattr(audit_helper, 'audit_log', AsyncMock(side_effect=RuntimeError('delete audit unavailable')))
    with pytest.raises(RuntimeError, match='delete audit unavailable'):
        await spa.delete_appointment('a', current_user=user())
    assert await wired.spa_appointments.count_documents({'id': 'a'}) == 1


async def test_concurrent_completion_and_delete_cannot_leave_an_orphan_charge(wired):
    results = await asyncio.gather(complete(), spa.delete_appointment('a', current_user=user()), return_exceptions=True)
    assert sum(isinstance(result, dict) for result in results) == 1
    assert all(isinstance(result, dict) or isinstance(result, HTTPException) and result.status_code in {404, 409}
               for result in results)
    appt = await wired.spa_appointments.find_one({'id': 'a'})
    charges = await wired.folio_charges.count_documents({'source_spa_appointment_id': 'a'})
    assert (appt is not None and appt['status'] == 'completed' and charges == 1) or (appt is None and charges == 0)


async def test_sold_package_partial_cancellation_credits_only_unserved_meal(wired, monkeypatch):
    from core.integrations import operational_gl_bridge as bridge
    from domains.pms.pos_fnb import reservation_store
    from routers import spa_dining_packages as packages
    from routers.finance.accounting import folio_charge_to_invoice_items

    monkeypatch.setattr(packages, "get_system_db", lambda: wired)
    monkeypatch.setattr(packages, "get_tenant_currency", AsyncMock(return_value=("TRY", "₺")))
    monkeypatch.setattr(packages, "_publish_package_posting", AsyncMock())
    await wired.spa_therapists.insert_one({"tenant_id": "t", "id": "therapist"})
    await wired.spa_rooms.insert_one({"tenant_id": "t", "id": "room"})
    await wired.pos_outlets.insert_one({"tenant_id": "t", "id": "outlet"})
    await wired.table_layouts.insert_one({"tenant_id": "t", "id": "table", "outlet_id": "outlet", "table_number": "1"})
    await packages.add_package_tariff("pkg_zen_dine", packages.PackageTariffIn(
        valid_from="2026-10-25", currency="TRY", spa_gross=1920, spa_vat_rate=20, dining_vat_rate=10,
        reference="QA sold package tariff"), user())
    sale = await packages.create_package_booking(packages.PackageBookingRequest(package_id="pkg_zen_dine",
        spa_therapist_id="therapist", spa_room_id="room", dining_outlet_id="outlet", dining_table_number="1",
        guest_name="QA", starts_at="2026-10-25T11:00:00+03:00", reservation_id="b", charge_to_room=True), user())
    async def cancel():
        return await packages.cancel_package_meal(sale["booking_id"], packages.DiningCancellationRequest(reason="Unused meal"), user())

    with pytest.raises(HTTPException, match="Spa hizmetinin"):
        await cancel()
    await spa.change_status(sale["spa_appointment_id"], spa.StatusUpdate(status="completed"), current_user=user())
    await wired.tenant_settings.update_one({"tenant_id": "t"}, {"$set": {"business_date": "2026-10-26"}})
    receipt, replay = await asyncio.gather(cancel(), cancel())
    assert receipt == replay
    assert (receipt["gross"], receipt["net"], receipt["vat"], receipt["business_date"]) == (1280, 1163.64, 116.36, "2026-10-26")
    assert await wired.folio_charges.count_documents({}) == 2
    assert (await wired.folios.find_one({"id": "actual-folio"}))["balance"] == 1920
    assert (await wired.bookings.find_one({"id": "b"}))["balance"] == 1920
    assert (await wired.spa_appointments.find_one({"id": sale["spa_appointment_id"]}))["status"] == "completed"
    table = await wired.pos_table_reservations.find_one({"id": sale["dining_reservation_id"]})
    assert table["status"] == "cancelled"
    await reservation_store.create(wired, "t", "manager", outlet_id="outlet", table_id="table",
        guest_name="Next", pax=2, res_date=table["res_date"], res_time=table["res_time"])
    credit = await wired.folio_charges.find_one({"id": receipt["charge_id"]})
    assert folio_charge_to_invoice_items(credit)[0]["total"] == -1280
    await wired.gl_operational_mappings.insert_one({"tenant_id": "t", **bridge.DEFAULT_MAPPING, "enabled": True,
        "spa_package_spa_account_code": "600.01", "spa_package_dining_account_code": "600.02"})
    for code in ["120", "391", "600", "600.01", "600.02"]:
        await wired.gl_accounts.insert_one({"tenant_id": "t", "code": code, "name": code, "active": True})
    await bridge.post_night_audit_daily_to_gl(wired, "t", "2026-10-26", run_id="next-day")
    lines = (await wired.gl_journal_entries.find_one({"source_ref": "next-day"}))["lines"]
    assert {row["account_code"]: (row["debit"], row["credit"]) for row in lines} == {
        "600.02": (1163.64, 0), "391": (116.36, 0), "120": (0, 1280)}
