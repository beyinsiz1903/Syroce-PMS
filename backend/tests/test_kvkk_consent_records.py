"""KVKK consent by purpose, tied to the text version the guest saw."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from routers import kvkk_consent_records as kc


def _match(doc, flt):
    for key, cond in flt.items():
        if isinstance(cond, dict) and "$in" in cond:
            if doc.get(key) not in cond["$in"]:
                return False
        elif doc.get(key) != cond:
            return False
    return True


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, key, direction):
        self.rows.sort(key=lambda r: str(r.get(key) or ""), reverse=direction < 0)
        return self

    async def to_list(self, _n):
        return [dict(r) for r in self.rows]


class _Coll:
    def __init__(self):
        self.rows = []

    async def find_one(self, flt, _proj=None):
        return next((dict(r) for r in self.rows if _match(r, flt)), None)

    def find(self, flt, _proj=None):
        return _Cursor([r for r in self.rows if _match(r, flt)])

    async def insert_one(self, doc):
        self.rows.append(dict(doc))

    async def update_one(self, flt, update, upsert=False):
        for row in self.rows:
            if _match(row, flt):
                row.update(update["$set"])
                return SimpleNamespace(matched_count=1)
        if upsert:
            self.rows.append({k: v for k, v in flt.items() if v is not None} | update["$set"])
        return SimpleNamespace(matched_count=0)

    async def update_many(self, flt, update):
        for row in self.rows:
            if _match(row, flt):
                row.update(update["$set"])


class _Db:
    def __init__(self):
        self._c = {}

    def __getattr__(self, name):
        return self._c.setdefault(name, _Coll())


USER = SimpleNamespace(tenant_id="t1", email="desk@hotel.test")
TEXT = "Kişisel verileriniz konaklama sözleşmesinin kurulması ve ifası amacıyla işlenir. " * 2


@pytest.fixture
def fake_db(monkeypatch):
    fake = _Db()
    fake.guests.rows.append({"tenant_id": "t1", "id": "g1", "name": "Ada Lovelace", "kvkk_consent": False})
    monkeypatch.setattr(kc, "db", fake)
    return fake


def _consent(purpose="ticari_ileti", granted=True, version=1):
    return kc.ConsentIn(purpose=purpose, granted=granted, text_version=version, channel="in_person")


def test_consent_needs_the_hotels_text_first(fake_db):
    with pytest.raises(HTTPException) as err:
        asyncio.run(kc.record_consent("g1", _consent(), USER, None))
    assert err.value.status_code == 409


def test_consent_records_purpose_and_text_version(fake_db):
    asyncio.run(kc.save_text("ticari_ileti", kc.ConsentTextIn(text=TEXT), USER, None))
    row = asyncio.run(kc.record_consent("g1", _consent(), USER, None))
    assert row["purpose"] == "ticari_ileti" and row["text_version"] == 1
    assert row["text_hash"] == kc.text_hash(TEXT)
    assert asyncio.run(kc.has_active_consent("t1", "g1", "ticari_ileti"))
    assert fake_db.kvkk_audit_log.rows[0]["action"] == "consent_recorded"


def test_stale_text_version_is_refused(fake_db):
    asyncio.run(kc.save_text("ticari_ileti", kc.ConsentTextIn(text=TEXT), USER, None))
    asyncio.run(kc.save_text("ticari_ileti", kc.ConsentTextIn(text=TEXT + " Ek madde."), USER, None))
    with pytest.raises(HTTPException) as err:
        asyncio.run(kc.record_consent("g1", _consent(version=1), USER, None))
    assert err.value.status_code == 409
    assert len(fake_db.kvkk_consent_text_versions.rows) == 2


def test_new_answer_supersedes_and_withdrawal_is_kept(fake_db):
    asyncio.run(kc.save_text("ticari_ileti", kc.ConsentTextIn(text=TEXT), USER, None))
    asyncio.run(kc.record_consent("g1", _consent(granted=True), USER, None))
    asyncio.run(kc.record_consent("g1", _consent(granted=False), USER, None))
    result = asyncio.run(kc.guest_consents("g1", USER, None))
    assert result["state"]["ticari_ileti"]["granted"] is False
    assert sorted(r["status"] for r in result["history"]) == ["declined", "superseded"]
    assert not asyncio.run(kc.has_active_consent("t1", "g1", "ticari_ileti"))


def test_notice_cannot_be_declined_and_marks_guest(fake_db):
    asyncio.run(kc.save_text("aydinlatma", kc.ConsentTextIn(text=TEXT), USER, None))
    with pytest.raises(HTTPException) as err:
        asyncio.run(kc.record_consent("g1", _consent("aydinlatma", granted=False), USER, None))
    assert err.value.status_code == 422
    asyncio.run(kc.record_consent("g1", _consent("aydinlatma"), USER, None))
    assert fake_db.guests.rows[0]["kvkk_consent"] is True
