"""Arama Türkçe harflere ve aksanlara duyarsız; eski kayıtlar bir kez yeniden anahtarlanır."""

import pytest

from bootstrap.phases import search_normalize as phase
from security.search_ngram import ngram_match, normalize_ngram_value, trigrams
from security.search_normalize import normalize_search_value, prefix_condition


@pytest.mark.parametrize(("stored", "typed"), [
    ("İSTANBUL", "istanbul"), ("IŞIK", "ışık"), ("Işık", "isik"), ("Şükrü Çağlar", "sukru caglar"),
    ("ÖZGÜR", "özgür"), ("Gül", "GUL"), ("José", "jose"),
])
def test_same_key_for_turkish_and_plain_spelling(stored, typed):
    assert normalize_search_value(stored) == normalize_search_value(typed)
    assert normalize_ngram_value(stored) == normalize_ngram_value(typed)


def test_prefix_and_infix_match_turkish_names():
    key = normalize_search_value("Şükrü Yılmaz")
    condition = prefix_condition("name", "sükrü y")["name_lower"]
    assert condition["$gte"] <= key < condition["$lt"]
    assert ngram_match({"name": "Şükrü Yılmaz"}, "ılma", collection="guests")
    assert set(trigrams("YILMAZ")) == set(trigrams("yilmaz"))


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def __aiter__(self):
        self._it = iter(self.rows)
        return self

    async def __anext__(self):
        try:
            return dict(next(self._it))
        except StopIteration:
            raise StopAsyncIteration from None


class _Coll:
    def __init__(self, rows=None):
        self.rows = rows or []
        self.markers = {}

    def find(self, _query, _projection=None):
        return _Cursor(self.rows)

    async def bulk_write(self, ops, ordered=False):
        for op in ops:
            doc = next(row for row in self.rows if row["_id"] == op._filter["_id"])
            doc.update(op._doc["$set"])
        return type("R", (), {"modified_count": len(ops)})

    async def find_one(self, query):
        return self.markers.get(query["_id"]) if self.markers.get(query["_id"], {}).get("done") else None

    async def update_one(self, query, update, upsert=False):
        self.markers[query["_id"]] = {**update.get("$set", {})}


class _DB(dict):
    def __missing__(self, key):
        self[key] = _Coll()
        return self[key]


async def test_v2_backfill_rewrites_old_keys_once():
    raw_db = _DB()
    raw_db["guests"] = _Coll([
        {"_id": 1, "tenant_id": "t", "name": "İSMAİL IŞIK", "name_lower": "i̇smai̇l işik"},
        {"_id": 2, "tenant_id": "t", "name": "Ali Veli", "name_lower": "ali veli", "first_name": "Ali", "first_name_lower": "ali"},
    ])
    first = await phase.backfill_search_normalize_fields(raw_db)
    assert first["guests"] == 1  # only the row whose key changed is written
    assert raw_db["guests"].rows[0]["name_lower"] == "ismail isik"
    assert raw_db["search_normalize_backfill"].markers["guests:v2"]["done"] is True
    raw_db["guests"].rows[0]["name_lower"] = "elle yazilmis"
    await phase.backfill_search_normalize_fields(raw_db)
    assert raw_db["guests"].rows[0]["name_lower"] == "elle yazilmis"  # marker stops a second pass


async def test_v2_ngram_backfill_recomputes_existing_tokens():
    raw_db = _DB()
    raw_db["guests"] = _Coll([{"_id": 1, "tenant_id": "t", "name": "IŞIK", "_ng_name": ["işi", "şik"]}])
    await phase.backfill_ngram_fields(raw_db)
    assert sorted(raw_db["guests"].rows[0]["_ng_name"]) == sorted(trigrams("isik"))
