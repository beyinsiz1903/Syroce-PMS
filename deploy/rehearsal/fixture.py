"""Synthetic financial fixture; executable only inside the isolated CI backend."""
import asyncio
import hashlib
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from bson import json_util
from motor.motor_asyncio import AsyncIOMotorClient

from core import audit_chain
from core.security import hash_password
from models.schemas import Folio, FolioCharge, Tenant, User
from shared_kernel.gl_posting import compute_journal_entry_hash, verify_journal_entry_hash

TENANT = 'fixture-recovery-tenant'
FIXED = {'tenants': TENANT, 'users': 'fixture-recovery-user', 'guests': 'fixture-recovery-guest',
         'rooms': 'fixture-recovery-room', 'bookings': 'fixture-recovery-booking',
         'folios': 'fixture-recovery-folio', 'folio_charges': 'fixture-recovery-charge',
         'gl_journal_entries': 'fixture-recovery-journal'}


async def main(mode):
    assert os.environ['DB_NAME'] == 'rollback_rehearsal'
    assert urlsplit(os.environ['MONGO_URL']).hostname == 'rehearsal-mongo'
    client = AsyncIOMotorClient(os.environ['MONGO_URL'])
    database = client[os.environ['DB_NAME']]
    try:
        if mode == 'seed':
            assert await database.users.count_documents({'id': FIXED['users']}) == 0
            now = datetime.now(UTC)
            tenant = Tenant(id=TENANT, property_name='Synthetic Recovery Hotel').model_dump(mode='json')
            tenant.update(currency='TRY', base_currency='TRY', subscription_plan='core_small_hotel')
            await database.tenants.insert_one(tenant)
            user = User(id=FIXED['users'], tenant_id=TENANT, email='recovery.operator@example.com',
                        name='Recovery Operator', role='admin').model_dump(mode='json')
            user['hashed_password'] = hash_password('SyntheticRecoveryFixture-Only-29')
            await database.users.insert_one(user)
            await database.guests.insert_one({'id': FIXED['guests'], 'tenant_id': TENANT, 'name': 'Deniz Aksoy',
                                             'first_name': 'Deniz', 'last_name': 'Aksoy'})
            await database.rooms.insert_one({'id': FIXED['rooms'], 'tenant_id': TENANT, 'room_number': '901',
                                            'room_type': 'standard', 'status': 'occupied'})
            await database.bookings.insert_one({'id': FIXED['bookings'], 'tenant_id': TENANT,
                'guest_id': FIXED['guests'], 'room_id': FIXED['rooms'], 'status': 'checked_in',
                'check_in': now.isoformat(), 'check_out': (now + timedelta(days=1)).isoformat(), 'total_amount': 120,
                'currency': 'TRY'})
            folio = Folio(id=FIXED['folios'], tenant_id=TENANT, booking_id=FIXED['bookings'],
                          folio_number='FIXTURE-1', folio_type='guest', guest_id=FIXED['guests'], currency='TRY')
            await database.folios.insert_one(folio.model_dump(mode='json'))
            charge = FolioCharge(id=FIXED['folio_charges'], tenant_id=TENANT, folio_id=FIXED['folios'],
                booking_id=FIXED['bookings'], charge_category='food', description='Synthetic recovery charge',
                unit_price=100, amount=100, subtotal=100, vat_rate=20, vat_amount=20, total=120)
            await database.folio_charges.insert_one(charge.model_dump(mode='json'))
            journal = {'id': FIXED['gl_journal_entries'], 'tenant_id': TENANT, 'entry_no': 'FIXTURE-1',
                'date': now.date().isoformat(), 'status': 'posted',
                'lines': [{'account_code': '120', 'debit': 120, 'credit': 0},
                          {'account_code': '600', 'debit': 0, 'credit': 100},
                          {'account_code': '391', 'debit': 0, 'credit': 20}]}
            journal['entry_hash'] = compute_journal_entry_hash(journal)
            await database.gl_journal_entries.insert_one(journal)
            await database.gl_journal_entries.create_index([('tenant_id', 1), ('entry_no', 1)], unique=True, name='ux_gl_journal_entry_no')
            await audit_chain.append_audit_log(database, {'id': 'fixture-recovery-audit', 'tenant_id': TENANT,
                'action': 'synthetic_fixture_seeded', 'timestamp': now.isoformat()}, require_chain=True)
        elif mode == 'snapshot':
            docs = {}
            for collection, identifier in FIXED.items():
                docs[collection] = await database[collection].find_one({'id': identifier})
                assert docs[collection] is not None
            digest = hashlib.sha256(json_util.dumps(docs, sort_keys=True).encode()).hexdigest()
            print(json.dumps({'snapshot_sha256': digest, 'collections': len(docs)}))
            return
        elif mode == 'verify':
            charge = await database.folio_charges.find_one({'id': FIXED['folio_charges']})
            assert charge['amount'] == 100 and charge['vat_amount'] == 20 and charge['total'] == 120
            journal = await database.gl_journal_entries.find_one({'id': FIXED['gl_journal_entries']})
            assert verify_journal_entry_hash(journal)
            assert sum(r['debit'] for r in journal['lines']) == sum(r['credit'] for r in journal['lines']) == 120
            audit = await database.audit_logs.find_one({'id': 'fixture-recovery-audit'})
            assert audit['record_hash'] == audit_chain.compute_record_hash(audit, audit['seq'], audit['prev_hash'])
            assert await database.folio_charges.count_documents({'id': 'fixture-after-backup'}) == 0
            before = await database.audit_chain_state.find_one({'_id': TENANT})
            appended = await audit_chain.append_audit_log(database, {'id': 'fixture-post-restore-audit', 'tenant_id': TENANT,
                'action': 'synthetic_recovery_continued', 'timestamp': datetime.now(UTC).isoformat()}, require_chain=True)
            assert appended['seq'] == before['seq'] + 1 and appended['prev_hash'] == before['last_hash']
            indexes = await database.gl_journal_entries.index_information()
            assert any(v.get('unique') for k, v in indexes.items() if k != '_id_')
        else:
            raise ValueError('Unknown fixture mode')
        print(json.dumps({'fixture': mode, 'status': 'passed'}))
    finally:
        client.close()


if __name__ == '__main__':
    asyncio.run(main(sys.argv[1]))
