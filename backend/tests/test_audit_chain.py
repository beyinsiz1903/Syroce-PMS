"""
Tests: Tamper-evident audit hash chain (Task #568).

Validates:
  - compute_record_hash determinism + tamper-sensitivity (content + chain links)
  - verify_chain detects content tampering, link tampering, and deletion gaps
  - verify_chain treats legacy (unchained) rows as skipped, not broken
  - the first record in a window is treated as the chain start

These tests are pure: compute_record_hash needs no DB, and verify_chain is
exercised against an in-memory fake system db, so they run without Mongo.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest

from core import audit_chain
from core.audit_chain import compute_record_hash, verify_chain


def _entry(**over):
    base = {
        "tenant_id": "t1",
        "actor_id": "u1",
        "operation_name": "folio_payment_voided",
        "action": "folio_payment_voided",
        "target_type": "payment",
        "entity_type": "payment",
        "target_id": "p1",
        "entity_id": "p1",
        "result_status": "success",
        "severity": "warning",
        "before_snapshot": {"voided": False},
        "after_snapshot": {"voided": True},
        "ip_address": "203.0.113.7",
        "user_agent": "pytest-agent/1.0",
        "timestamp": "2026-06-12T10:00:00+00:00",
    }
    base.update(over)
    return base


# ── compute_record_hash ───────────────────────────────────

def test_hash_is_deterministic():
    e = _entry()
    assert compute_record_hash(e, 1, "") == compute_record_hash(dict(e), 1, "")


def test_hash_changes_when_content_changes():
    e = _entry()
    h1 = compute_record_hash(e, 1, "")
    h2 = compute_record_hash(_entry(after_snapshot={"voided": False}), 1, "")
    assert h1 != h2


def test_hash_changes_with_seq_and_prev():
    e = _entry()
    assert compute_record_hash(e, 1, "") != compute_record_hash(e, 2, "")
    assert compute_record_hash(e, 1, "") != compute_record_hash(e, 1, "abc")


def test_unhashed_fields_do_not_affect_hash():
    # `details`/`id` are not in the hashed set — changing them must not move the hash.
    e = _entry()
    h1 = compute_record_hash(e, 1, "")
    e2 = _entry()
    e2["details"] = "totally different free text"
    e2["id"] = "some-uuid"
    assert compute_record_hash(e2, 1, "") == h1


# ── verify_chain (in-memory fake system db) ────────────────

class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def sort(self, *a, **k):
        return self

    def limit(self, *a, **k):
        return self

    async def to_list(self, *a, **k):
        return list(self._rows)


def _ts_match(value, cond):
    """Minimal $gte/$lt support over comparable (str/datetime) timestamps."""
    if not isinstance(cond, dict):
        return value == cond
    ok = True
    if "$gte" in cond:
        ok = ok and value is not None and value >= cond["$gte"]
    if "$lt" in cond:
        ok = ok and value is not None and value < cond["$lt"]
    return ok


class _FakeColl:
    def __init__(self, rows):
        self._rows = rows

    def find(self, query, projection=None):
        seq_filter = query.get("seq", {})
        rows = [
            r for r in self._rows
            if r.get("tenant_id") == query.get("tenant_id") and "record_hash" in r
            and isinstance(r.get("seq"), (int, float)) and not isinstance(r.get("seq"), bool)
            and seq_filter.get("$gt", float("-inf")) < r["seq"] <= seq_filter.get("$lte", float("inf"))
        ]
        rows.sort(key=lambda r: r.get("seq", 0))
        return _FakeCursor(rows)

    async def count_documents(self, query):
        n = 0
        for r in self._rows:
            if r.get("tenant_id") != query.get("tenant_id"):
                continue
            rh = query.get("record_hash")
            if isinstance(rh, dict) and "$exists" in rh:
                has = "record_hash" in r
                if has != rh["$exists"]:
                    continue
            if '$or' in query:
                seq = r.get('seq')
                if isinstance(seq, int) and not isinstance(seq, bool) and seq >= 1:
                    continue
            ts_cond = query.get("timestamp")
            if ts_cond is not None and not _ts_match(r.get("timestamp"), ts_cond):
                continue
            n += 1
        return n


class _FakeStateColl:
    def __init__(self, state):
        self._state = state

    async def find_one(self, _query, _projection=None):
        return self._state


class _FakeDB:
    def __init__(self, rows, archive_rows=None, chain_state=None):
        all_rows = list(rows) + list(archive_rows or [])
        tip = max(all_rows, key=lambda row: row.get("seq", 0), default=None)
        self._colls = {
            "audit_logs": _FakeColl(rows),
            "audit_logs_archive": _FakeColl(archive_rows or []),
            "audit_chain_state": _FakeStateColl(
                chain_state
                if chain_state is not None
                else ({"seq": tip.get("seq"), "last_hash": tip.get("record_hash")} if tip else None)
            ),
        }
        self.audit_logs = self._colls["audit_logs"]
        self.audit_logs_archive = self._colls["audit_logs_archive"]

    def __getitem__(self, name):
        return self._colls[name]


def _chained_rows(n, tenant_id="t1"):
    """Build a valid n-record chain the way append_audit_log would."""
    rows = []
    prev = ""
    for i in range(1, n + 1):
        seq = i
        e = _entry(tenant_id=tenant_id, target_id=f"p{i}", entity_id=f"p{i}",
                   timestamp=f"2026-06-12T10:0{i}:00+00:00")
        rh = compute_record_hash(e, seq, prev)
        e.update({"id": f"id{i}", "seq": seq, "prev_hash": prev, "record_hash": rh})
        rows.append(e)
        prev = rh
    return rows


@pytest.fixture
def patch_sysdb(monkeypatch):
    def _install(rows, archive_rows=None, chain_state=None):
        monkeypatch.setattr(audit_chain, "_system_db", lambda: _FakeDB(rows, archive_rows, chain_state))
    return _install


async def test_verify_clean_chain_ok(patch_sysdb):
    patch_sysdb(_chained_rows(5))
    res = await verify_chain("t1")
    assert res["ok"] is True
    assert res["checked"] == 5
    assert res["breaks"] == []
    assert res["last_seq"] == 5


async def test_verify_detects_content_tamper(patch_sysdb):
    rows = _chained_rows(5)
    # Mutate a stored field WITHOUT recomputing its hash → content mismatch.
    rows[2]["after_snapshot"] = {"voided": False, "amount": 9999}
    patch_sysdb(rows)
    res = await verify_chain("t1")
    assert res["ok"] is False
    assert any(b["reason"] == "content_hash_mismatch" and b["seq"] == 3 for b in res["breaks"])


async def test_verify_detects_deletion_gap(patch_sysdb):
    rows = _chained_rows(5)
    # Delete the 3rd record → record 4's prev_hash no longer matches record 2.
    del rows[2]
    patch_sysdb(rows)
    res = await verify_chain("t1")
    assert res["ok"] is False
    assert any(b["reason"] == "prev_hash_mismatch" for b in res["breaks"])


async def test_verify_detects_deleted_chain_tip_via_durable_state(patch_sysdb):
    full = _chained_rows(5)
    # Removing the tip used to leave all remaining prev_hash links valid. The
    # committed chain-state tip makes that deletion fail-visible.
    patch_sysdb(
        full[:-1],
        chain_state={"seq": 5, "last_hash": full[-1]["record_hash"]},
    )
    res = await verify_chain("t1")
    assert res["ok"] is False
    assert any(b["reason"] == "chain_state_tip_mismatch" for b in res["breaks"])


async def test_verify_skips_legacy_unchained_rows(patch_sysdb):
    rows = _chained_rows(3)
    legacy = _entry(tenant_id="t1", target_id="legacy")
    legacy["id"] = "legacy"  # no record_hash → must be skipped
    patch_sysdb(rows + [legacy])
    res = await verify_chain("t1")
    assert res["ok"] is True
    assert res["checked"] == 3  # legacy row not counted


async def test_verify_first_record_not_compared_to_predecessor(patch_sysdb):
    # A window that starts mid-chain (first row has a non-empty prev_hash) must
    # not be flagged just because its predecessor is outside the window.
    rows = _chained_rows(5)
    window = rows[2:]  # starts at seq 3 with a real prev_hash
    patch_sysdb(window)
    res = await verify_chain("t1")
    assert res["ok"] is True
    assert res["checked"] == 3


# ── Fail-visible: post-genesis unchained gaps ──────────────

async def test_verify_flags_post_genesis_unchained_gap(patch_sysdb):
    # A record written AFTER the chain genesis but lacking a record_hash is a
    # silent linking failure and MUST force ok=False (not silently skipped).
    rows = _chained_rows(3)  # timestamps 10:01..10:03
    gap = _entry(tenant_id="t1", target_id="gap",
                 timestamp="2026-06-12T10:05:00+00:00")
    gap["id"] = "gap"  # no record_hash, AFTER genesis
    patch_sysdb(rows + [gap])
    res = await verify_chain("t1")
    assert res["ok"] is False
    assert res["unverifiable"] == 1
    assert any(b["reason"] == "unverifiable_unchained_records" for b in res["breaks"])
    assert res["checked"] == 3  # only chained rows are walked


async def test_verify_legacy_before_genesis_is_not_a_gap(patch_sysdb):
    # A record written BEFORE the genesis is honest legacy → skipped, ok stays True.
    rows = _chained_rows(3)  # genesis at 10:01
    legacy = _entry(tenant_id="t1", target_id="legacy",
                    timestamp="2026-06-12T09:00:00+00:00")
    legacy["id"] = "legacy"  # no record_hash, BEFORE genesis
    patch_sysdb(rows + [legacy])
    res = await verify_chain("t1")
    assert res["ok"] is True
    assert res["unverifiable"] == 0
    assert res["legacy_skipped"] == 1


# ── Hot + archive union ────────────────────────────────────

async def test_verify_unions_hot_and_archive(patch_sysdb):
    # Records 1-2 archived, 3-5 still hot: the chain must verify continuously.
    full = _chained_rows(5)
    archive_rows = full[:2]
    hot_rows = full[2:]
    patch_sysdb(hot_rows, archive_rows=archive_rows)
    res = await verify_chain("t1")
    assert res["ok"] is True
    assert res["checked"] == 5
    assert res["last_seq"] == 5


async def test_verify_detects_tamper_in_archive(patch_sysdb):
    full = _chained_rows(5)
    archive_rows = [dict(r) for r in full[:2]]
    archive_rows[1]["after_snapshot"] = {"voided": False, "amount": 1}  # tamper archived row
    patch_sysdb(full[2:], archive_rows=archive_rows)
    res = await verify_chain("t1")
    assert res["ok"] is False
    assert any(b["reason"] == "content_hash_mismatch" and b["seq"] == 2 for b in res["breaks"])


@pytest.mark.parametrize("tamper", [False, True])
async def test_concurrent_append_is_outside_captured_horizon_but_does_not_hide_tamper(monkeypatch, tamper):
    rows = _chained_rows(6)
    captured = {"seq": 5, "last_hash": rows[4]["record_hash"]}
    latest = {"seq": 6, "last_hash": rows[5]["record_hash"]}
    if tamper:
        rows[1]["after_snapshot"] = {"amount": 9999}
    database = _FakeDB(rows)
    states = iter([captured, latest])
    async def read_state(*_args, **_kwargs):
        return next(states)
    database['audit_chain_state'].find_one = read_state
    monkeypatch.setattr(audit_chain, "_system_db", lambda: database)
    result = await verify_chain('t1')
    assert result['as_of_seq'] == result['last_seq'] == result['checked'] == 5
    assert result['observed_latest_seq'] == 6 and result['concurrent_appends']
    assert not any(row['reason'] == 'chain_state_tip_mismatch' for row in result['breaks'])
    assert result['ok'] is (not tamper)
    if tamper:
        assert any(row['reason'] == 'content_hash_mismatch' for row in result['breaks'])


@pytest.mark.parametrize('latest_kind', ['hash_changed', 'state_deleted', 'seq_regressed'])
async def test_state_mutation_cannot_masquerade_as_concurrent_append(monkeypatch, latest_kind):
    rows = _chained_rows(3)
    captured = {'seq': 3, 'last_hash': rows[-1]['record_hash']}
    latest = None if latest_kind == 'state_deleted' else {**captured, **({'seq': 2} if latest_kind == 'seq_regressed' else {'last_hash': 'modified'})}
    database = _FakeDB(rows)
    states = iter([captured, latest])
    async def read_state(*_args, **_kwargs):
        return next(states)
    database['audit_chain_state'].find_one = read_state
    monkeypatch.setattr(audit_chain, '_system_db', lambda: database)
    result = await verify_chain('t1')
    assert not result['ok'] and not result['concurrent_appends']
    assert any(row['reason'] == 'chain_state_changed_without_append' for row in result['breaks'])


async def test_genesis_created_during_scan_is_inconclusive_not_clean_or_deleted(monkeypatch):
    rows = _chained_rows(1)
    database = _FakeDB(rows)
    states = iter([None, {'seq': 1, 'last_hash': rows[0]['record_hash']}])
    async def read_state(*_args, **_kwargs):
        return next(states)
    database['audit_chain_state'].find_one = read_state
    monkeypatch.setattr(audit_chain, '_system_db', lambda: database)
    result = await verify_chain('t1')
    assert not result['ok'] and result['degraded'] and result['retryable']
    assert result['checked'] == 0 and result['as_of_seq'] is None
    assert not any(row['reason'] == 'chain_state_tip_mismatch' for row in result['breaks'])


async def test_missing_commitment_cannot_hide_existing_chained_rows(monkeypatch):
    database = _FakeDB(_chained_rows(2))
    database['audit_chain_state']._state = None
    monkeypatch.setattr(audit_chain, '_system_db', lambda: database)
    result = await verify_chain('t1')
    assert not result['ok'] and result['degraded']


async def test_invalid_sequence_cannot_disappear_behind_numeric_horizon(monkeypatch):
    database = _FakeDB(_chained_rows(2))
    database.audit_logs._rows.append({**_entry(), 'id': 'bad', 'seq': 'not-an-integer', 'record_hash': 'bad'})
    monkeypatch.setattr(audit_chain, '_system_db', lambda: database)
    result = await verify_chain('t1')
    assert not result['ok']
    assert any(row['reason'] == 'invalid_sequence_records' for row in result['breaks'])
