"""Posted journal entries handed to Logo/Netsis once, with the hotel's account codes."""

import asyncio
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from domains.accounting import erp_export as ex


def _match(doc, flt):
    for key, cond in flt.items():
        value = doc.get(key)
        if isinstance(cond, dict):
            if "$in" in cond and value not in cond["$in"]:
                return False
            if "$gte" in cond and not (value is not None and value >= cond["$gte"]):
                return False
            if "$lte" in cond and not (value is not None and value <= cond["$lte"]):
                return False
        elif value != cond:
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, *_a):
        return self

    async def to_list(self, _n):
        return [dict(r) for r in self.rows]


class _Coll:
    def __init__(self):
        self.rows = []

    async def find_one(self, flt, _p=None):
        return next((dict(r) for r in self.rows if _match(r, flt)), None)

    def find(self, flt, _p=None):
        return _Cursor([r for r in self.rows if _match(r, flt)])

    async def insert_one(self, doc):
        if "_id" in doc and any(r.get("_id") == doc["_id"] for r in self.rows):
            raise DuplicateKeyError("dup")
        self.rows.append(dict(doc))

    async def update_one(self, flt, update, upsert=False):
        for row in self.rows:
            if _match(row, flt):
                row.update(update["$set"])
                return
        if upsert:
            self.rows.append({**flt, **update["$set"]})

    async def delete_many(self, flt):
        self.rows = [r for r in self.rows if not _match(r, flt)]


class _Db:
    def __init__(self):
        self._c = {}

    def __getattr__(self, name):
        return self._c.setdefault(name, _Coll())


USER = SimpleNamespace(tenant_id="t1", role="finance", id="u1", email="f@h.test", is_super_admin=False)


def _entry(eid, day, status="posted"):
    return {"id": eid, "tenant_id": "t1", "status": status, "date": day, "entry_no": f"YEV-2026-{eid}",
            "memo": "Gün sonu", "source": "night_audit", "lines": [
                {"line_no": 0, "account_code": "120.01", "debit_minor": 118000, "credit_minor": 0},
                {"line_no": 1, "account_code": "600", "debit_minor": 0, "credit_minor": 100000},
                {"line_no": 2, "account_code": "391", "debit_minor": 0, "credit_minor": 18000}]}


@pytest.fixture
def fake_db(monkeypatch):
    fake = _Db()
    fake.gl_journal_entries.rows += [_entry("1", "2026-12-01"), _entry("2", "2026-12-02"), _entry("3", "2026-12-02", "draft")]
    monkeypatch.setattr(ex, "db", fake)
    return fake


def test_prefix_mapping_and_csv_format():
    rows, unmapped = ex.export_rows([_entry("1", "2026-12-01")], {"120": "120.01.001", "600": "600.01"})
    assert [r[3] for r in rows] == ["120.01.001", "600.01", "391"]
    assert unmapped == ["391"]
    text = ex.to_csv(rows).decode("utf-8")
    assert text.startswith("\ufeffFiş No;Fiş Tarihi")
    assert "1180,00;0,00" in text


def test_batch_takes_posted_entries_once(fake_db):
    batch = asyncio.run(ex.create_batch(ex.BatchIn(target="logo", start="2026-12-01", end="2026-12-31"), USER))
    assert batch["entry_ids"] == ["1", "2"]
    with pytest.raises(HTTPException) as err:
        asyncio.run(ex.create_batch(ex.BatchIn(target="logo", start="2026-12-01", end="2026-12-31"), USER))
    assert err.value.status_code == 409
    # A different program keeps its own record.
    other = asyncio.run(ex.create_batch(ex.BatchIn(target="netsis", start="2026-12-01", end="2026-12-31"), USER))
    assert len(other["entry_ids"]) == 2


def test_partial_mapping_is_refused(fake_db):
    asyncio.run(ex.save_mapping(ex.MappingIn(target="logo", account_map={"120": "120.01.001", "600": "600.01"}), USER))
    with pytest.raises(HTTPException) as err:
        asyncio.run(ex.create_batch(ex.BatchIn(target="logo", start="2026-12-01", end="2026-12-31"), USER))
    assert err.value.status_code == 422 and "391" in err.value.detail


def test_cancel_releases_entries(fake_db):
    batch = asyncio.run(ex.create_batch(ex.BatchIn(target="logo", start="2026-12-01", end="2026-12-31"), USER))
    asyncio.run(ex.cancel_batch(batch["id"], USER))
    again = asyncio.run(ex.create_batch(ex.BatchIn(target="logo", start="2026-12-01", end="2026-12-31"), USER))
    assert again["entry_ids"] == ["1", "2"]


def test_preview_totals_balance(fake_db):
    result = asyncio.run(ex.preview("netsis", "2026-12-01", "2026-12-31", USER))
    assert result["entry_count"] == 2 and result["line_count"] == 6
    assert Decimal(result["debit_total"]) == Decimal(result["credit_total"]) == Decimal("2360.00")


def test_reception_cannot_export(fake_db):
    with pytest.raises(HTTPException):
        asyncio.run(ex.preview("logo", "2026-12-01", "2026-12-31", SimpleNamespace(**{**USER.__dict__, "role": "front_desk"})))
