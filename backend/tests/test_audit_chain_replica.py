"""Real isolated replica-set acceptance; no production database is permitted."""
import asyncio
from types import SimpleNamespace

import pytest

from common.request_context import clear_request_context, set_request_context
from core import audit_chain
from core.tenant_db import AppendOnlyCollection

pytest_plugins = ("tests.test_report_ledger_mongo_acceptance",)


async def test_parallel_frontdesk_audit_writes_keep_both_tenant_chains_complete(ledger_db, monkeypatch):
    monkeypatch.setattr(audit_chain, "_system_db", lambda: ledger_db)
    tenants = {"busy-hotel": 50, "another-hotel": 8}
    await asyncio.gather(*(
        audit_chain.append_audit_log(ledger_db, {
            "id": f"{tenant}-{index}", "tenant_id": tenant, "actor_id": f"clerk-{index}",
            "operation_name": "frontdesk.checkin" if index % 2 else "frontdesk.checkout",
            "target_type": "booking", "target_id": f"booking-{index}", "result_status": "success",
        })
        for tenant, expected in tenants.items() for index in range(expected)
    ))

    for tenant, expected in tenants.items():
        chain = await audit_chain.verify_chain(tenant)
        assert chain["ok"] and chain["checked"] == chain["last_seq"] == expected, chain
        assert await ledger_db.audit_logs.count_documents({"tenant_id": tenant}) == expected


async def test_first_append_recovers_when_another_writer_creates_the_tenant_tip(ledger_db, monkeypatch):
    tenant = "first-audit-hotel"
    first = {"tenant_id": tenant, "id": "other-writer", "action": "frontdesk.checkin", "seq": 1, "prev_hash": ""}
    first["record_hash"] = audit_chain.compute_record_hash(first, 1, "")

    class ConcurrentCreation:
        def __getattr__(self, name):
            return getattr(ledger_db.audit_chain_state, name)

        async def find_one(self, *args, **kwargs):
            snapshot = await ledger_db.audit_chain_state.find_one(*args, **kwargs)
            if snapshot is None:
                await ledger_db.audit_chain_state.insert_one({"_id": tenant, "seq": 1, "last_hash": first["record_hash"]})
                await ledger_db.audit_logs.insert_one(first)
            return snapshot

    state = ConcurrentCreation()

    class DatabaseView:
        def __getitem__(self, name):
            return state if name == audit_chain.CHAIN_STATE_COLLECTION else ledger_db[name]

    monkeypatch.setattr(audit_chain, "_system_db", DatabaseView)
    added = await audit_chain.append_audit_log(ledger_db, {"tenant_id": tenant, "id": "current-writer", "action": "frontdesk.checkout"})
    assert added["seq"] == 2 and added["prev_hash"] == first["record_hash"]
    chain = await audit_chain.verify_chain(tenant)
    assert chain["ok"] and chain["checked"] == 2, chain


@pytest.mark.parametrize("rollback", [False, True])
async def test_real_mongo_request_attribution_and_chain_commit_together(ledger_db, monkeypatch, rollback):
    monkeypatch.setattr(audit_chain, "_system_db", lambda: ledger_db)
    guarded = SimpleNamespace(audit_logs=AppendOnlyCollection(ledger_db.audit_logs, "audit_logs"))
    set_request_context("203.0.113.8", "transactional-audit/1.0")
    try:
        async with await ledger_db.client.start_session() as session:
            session.start_transaction()
            await audit_chain.append_audit_log(guarded,
                {"tenant_id": "t1", "action": "folio_window_opened", "after_snapshot": {"folio_id": "f1"}},
                session=session, require_chain=True)
            if rollback:
                await session.abort_transaction()
            else:
                await session.commit_transaction()
    finally:
        clear_request_context()
    if rollback:
        assert await ledger_db.audit_logs.count_documents({}) == 0
        assert await ledger_db.audit_chain_state.count_documents({}) == 0
    else:
        row = await ledger_db.audit_logs.find_one({"tenant_id": "t1"})
        assert row["ip_address"] == "203.0.113.8" and row["user_agent"] == "transactional-audit/1.0"
        assert row["record_hash"] == audit_chain.compute_record_hash(row, row["seq"], row["prev_hash"])
        state = await ledger_db.audit_chain_state.find_one({"_id": "t1"})
        assert state["seq"] == row["seq"] == 1 and state["last_hash"] == row["record_hash"]


async def test_real_mongo_append_during_verification_is_not_a_false_tail_deletion(ledger_db, monkeypatch):
    monkeypatch.setattr(audit_chain, '_system_db', lambda: ledger_db)
    for n in range(2):
        await audit_chain.append_audit_log(ledger_db, {'id': str(n), 'tenant_id': 't1', 'action': 'source_committed',
            'timestamp': f'2026-10-25T14:00:0{n}Z'})
    original = await ledger_db.audit_logs.find({}).sort('seq', 1).to_list(None)

    class AppendAfterCapturedState:
        def __init__(self):
            self.injected = False
        def __getattr__(self, name):
            return getattr(ledger_db.audit_chain_state, name)
        async def find_one(self, *args, **kwargs):
            state = await ledger_db.audit_chain_state.find_one(*args, **kwargs)
            if not self.injected:
                self.injected = True
                await audit_chain.append_audit_log(ledger_db, {'id': 'concurrent', 'tenant_id': 't1',
                    'action': 'another_request', 'timestamp': '2026-10-25T14:00:03Z'})
            return state
    state = AppendAfterCapturedState()
    class DatabaseView:
        def __getitem__(self, name):
            return state if name == 'audit_chain_state' else ledger_db[name]
    monkeypatch.setattr(audit_chain, '_system_db', DatabaseView)
    result = await audit_chain.verify_chain('t1')
    assert result['ok'] and result['breaks'] == []
    assert result['as_of_seq'] == result['last_seq'] == 2
    assert result['observed_latest_seq'] == 3 and result['concurrent_appends']
    assert await ledger_db.audit_logs.find({'seq': {'$lte': 2}}).sort('seq', 1).to_list(None) == original
    # The next independent scan verifies the appended event as well.
    monkeypatch.setattr(audit_chain, '_system_db', lambda: ledger_db)
    assert (await audit_chain.verify_chain('t1'))['checked'] == 3


@pytest.mark.parametrize(("deleted_seq", "change_content", "expected_breaks"), [
    (3, False, {"chain_state_tip_mismatch"}),
    (2, False, {"prev_hash_mismatch"}),
    (None, True, {"content_hash_mismatch"}),
    (3, True, {"chain_state_tip_mismatch", "content_hash_mismatch"}),
])
async def test_real_mongo_integrity_errors_still_fail(ledger_db, monkeypatch, deleted_seq, change_content, expected_breaks):
    monkeypatch.setattr(audit_chain, '_system_db', lambda: ledger_db)
    for n in range(3):
        await audit_chain.append_audit_log(ledger_db, {'id': str(n), 'tenant_id': 't1', 'action': 'source_committed',
            'timestamp': f'2026-10-25T14:00:0{n}Z'})
    # Only this randomly-named isolated test database is mutated to prove detection.
    if deleted_seq is not None:
        await ledger_db.audit_logs.delete_one({"seq": deleted_seq})
    if change_content:
        await ledger_db.audit_logs.update_one({"seq": 1}, {"$set": {"action": "changed"}})
    result = await audit_chain.verify_chain('t1')
    assert not result['ok']
    assert result["tail_rows_reread"] == 0
    assert {row["reason"] for row in result["breaks"]} >= expected_breaks


@pytest.mark.parametrize("prior_entry", [False, True])
@pytest.mark.parametrize("tampered", [False, True])
async def test_verifier_rechecks_a_reserved_row_against_the_original_tip(ledger_db, monkeypatch, prior_entry, tampered):
    tenant = "pending-chain"
    monkeypatch.setattr(audit_chain, "_system_db", lambda: ledger_db)
    if prior_entry:
        await audit_chain.append_audit_log(ledger_db, {"tenant_id": tenant, "id": "prior", "action": "frontdesk.checkin"})

    reserved = asyncio.Event()
    allow_insert = asyncio.Event()

    class PendingAuditInsert:
        async def insert_one(self, document, **kwargs):
            reserved.set()
            await allow_insert.wait()
            if tampered:
                document = {**document, "action": "changed_after_hashing"}
            return await ledger_db.audit_logs.insert_one(document, **kwargs)

    writer = asyncio.create_task(audit_chain.append_audit_log(
        SimpleNamespace(audit_logs=PendingAuditInsert()),
        {"tenant_id": tenant, "id": "pending", "action": "frontdesk.checkout"},
    ))

    class CompleteWriteOnTailRead:
        def __getattr__(self, name):
            return getattr(ledger_db.audit_logs, name)

        def find(self, query, projection):
            cursor = ledger_db.audit_logs.find(query, projection)
            if "$gt" not in query["seq"]:
                return cursor

            class TailCursor:
                def sort(self, *args):
                    cursor.sort(*args)
                    return self

                def limit(self, *args):
                    cursor.limit(*args)
                    return self

                async def to_list(self, length):
                    allow_insert.set()
                    await writer
                    await audit_chain.append_audit_log(ledger_db, {
                        "tenant_id": tenant, "id": "later", "action": "another_request",
                    })
                    return await cursor.to_list(length)

            return TailCursor()

    hot = CompleteWriteOnTailRead()

    class DatabaseView:
        def __getitem__(self, name):
            return hot if name == audit_chain.HOT_COLLECTION else ledger_db[name]

    try:
        await asyncio.wait_for(reserved.wait(), timeout=5)
        monkeypatch.setattr(audit_chain, "_system_db", DatabaseView)
        result = await audit_chain.verify_chain(tenant)
    finally:
        allow_insert.set()
        await writer

    captured = 2 if prior_entry else 1
    assert result["checked"] == result["last_seq"] == result["as_of_seq"] == captured
    assert result["tail_rows_reread"] == 1
    assert result["concurrent_appends"] and result["observed_latest_seq"] == captured + 1
    assert result["ok"] is (not tampered)
    assert [row["reason"] for row in result["breaks"]] == (["content_hash_mismatch"] if tampered else [])


async def test_real_mongo_append_after_both_cursors_before_tip_read_matches_live_race(ledger_db, monkeypatch):
    monkeypatch.setattr(audit_chain, '_system_db', lambda: ledger_db)
    for n in range(2):
        await audit_chain.append_audit_log(ledger_db, {'id': str(n), 'tenant_id': 't1', 'action': 'source_committed'})
    class ArchiveCursor:
        def __init__(self, cursor):
            self.cursor = cursor
        def sort(self, *args):
            self.cursor = self.cursor.sort(*args)
            return self
        def limit(self, *args):
            self.cursor = self.cursor.limit(*args)
            return self
        async def to_list(self, length):
            result = await self.cursor.to_list(length)
            # Precisely the observed race: rows consumed, another request
            # commits, then the verifier reads the live state tip.
            await audit_chain.append_audit_log(ledger_db, {'id': 'new', 'tenant_id': 't1', 'action': 'concurrent'})
            return result
    archive = SimpleNamespace(find=lambda *args: ArchiveCursor(ledger_db.audit_logs_archive.find(*args)))
    archive.count_documents = ledger_db.audit_logs_archive.count_documents
    class DatabaseView:
        def __getitem__(self, name):
            return archive if name == 'audit_logs_archive' else ledger_db[name]
    monkeypatch.setattr(audit_chain, '_system_db', DatabaseView)
    result = await audit_chain.verify_chain('t1')
    assert result['ok'] and result['breaks'] == []
    assert result['checked'] == result['as_of_seq'] == 2 and result['observed_latest_seq'] == 3
    assert result['concurrent_appends']


async def test_real_mongo_limited_scan_discloses_its_incomplete_prefix(ledger_db, monkeypatch):
    monkeypatch.setattr(audit_chain, '_system_db', lambda: ledger_db)
    for n in range(3):
        await audit_chain.append_audit_log(ledger_db, {'id': str(n), 'tenant_id': 't1', 'action': 'source_committed'})
    result = await audit_chain.verify_chain('t1', limit=1)
    assert result['truncated'] and result['checked'] == result['last_seq'] == 1
    assert result['as_of_seq'] == 3 and result['breaks'] == []
