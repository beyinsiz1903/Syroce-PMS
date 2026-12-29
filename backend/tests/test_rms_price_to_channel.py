"""An accepted price recommendation reaches the channel calendar, or says why not.

Recommendations are per PMS room type and date. They are resolved to the one
provider room/rate pair the room type is sold under and written through the
rate manager's canonical bulk update; nothing is guessed.
"""

from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from domains.revenue.rms_router import pricing_strategy
from services import channel_rate_apply

USER = SimpleNamespace(tenant_id="t1", id="u1")


class _Find:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, _n):
        return list(self.rows)


class _Mappings:
    def __init__(self, rows):
        self.rows = rows

    def find(self, query, _projection=None):
        return _Find([row for row in self.rows if row.get("pms_room_type") == query.get("pms_room_type")])


def _db(exely=(), hotelrunner=()):
    return SimpleNamespace(exely_room_mappings=_Mappings(list(exely)), hotelrunner_room_mappings=_Mappings(list(hotelrunner)))


async def test_exely_room_type_resolves_to_its_single_price_mapping(monkeypatch):
    monkeypatch.setattr(channel_rate_apply, "db", _db(exely=[
        {"pms_room_type": "Deluxe", "exely_room_code": "DLX", "exely_rate_plan_code": "BAR"},
        {"pms_room_type": "Deluxe", "exely_room_code": "DLX", "exely_rate_plan_code": "OLD", "sync_price": False},
        {"pms_room_type": "Standard", "exely_room_code": "STD", "exely_rate_plan_code": "BAR"},
    ]))
    pairs = await channel_rate_apply.provider_pairs_for_room_type("t1", {"provider": "exely"}, "Deluxe")
    assert pairs == [("DLX", "BAR")]


async def test_hotelrunner_room_type_uses_cached_rate_plans(monkeypatch):
    monkeypatch.setattr(channel_rate_apply, "db", _db(hotelrunner=[{"pms_room_type": "Deluxe", "hr_inv_code": "HR-DLX"}]))
    detection = {"provider": "hotelrunner", "connection": {"cached_rooms": [
        {"inv_code": "HR-DLX", "rate_plan_id": 11},
        {"inv_code": "HR-STD", "rate_plan_id": 11},
    ]}}
    pairs = await channel_rate_apply.provider_pairs_for_room_type("t1", detection, "Deluxe")
    assert pairs == [("HR-DLX", "11")]


async def _patch_provider(monkeypatch, provider, pairs, bulk=None):
    async def _detect(_tenant):
        return {"provider": provider, "connection": {}}

    async def _pairs(*_args):
        return pairs

    monkeypatch.setattr(channel_rate_apply, "_detect_active_provider", _detect)
    monkeypatch.setattr(channel_rate_apply, "provider_pairs_for_room_type", _pairs)
    if bulk is not None:
        from domains.channel_manager import unified_rate_manager_router as unified

        monkeypatch.setattr(unified, "_apply_unified_bulk_update", bulk)


async def test_no_channel_manager_writes_nothing(monkeypatch):
    await _patch_provider(monkeypatch, None, [])
    out = await channel_rate_apply.apply_rate_to_channel(USER, "Deluxe", "2099-01-01", 2400)
    assert out["state"] == "no_channel_manager"


async def test_several_rate_plans_are_not_guessed(monkeypatch):
    calls = []

    async def _bulk(request, user, **_kw):
        calls.append(request)
        return {}

    await _patch_provider(monkeypatch, "exely", [("DLX", "BAR"), ("DLX", "HB")], _bulk)
    out = await channel_rate_apply.apply_rate_to_channel(USER, "Deluxe", "2099-01-01", 2400)
    assert out["state"] == "multiple_rate_plans"
    assert calls == []


async def test_single_pair_goes_through_the_rate_manager_for_that_date(monkeypatch):
    calls = []

    async def _bulk(request, user, **_kw):
        calls.append(request)
        return {"channel_push_count": 1, "provider_delivery_state": "QUEUED", "selected_channel_codes": []}

    await _patch_provider(monkeypatch, "exely", [("DLX", "BAR")], _bulk)
    out = await channel_rate_apply.apply_rate_to_channel(USER, "Deluxe", "2099-01-01", 2400)

    assert out["state"] == "queued"
    request = calls[0]
    assert (request.start_date, request.end_date, request.rate, request.update_fields) == ("2099-01-01", "2099-01-01", 2400, ["rate"])
    assert [(s.room_type_code, s.rate_plan_codes) for s in request.selections] == [("DLX", ["BAR"])]
    assert request.channel_codes is None


async def test_hotelrunner_without_chosen_ota_is_saved_locally_only(monkeypatch):
    async def _bulk(request, user, **_kw):
        return {"channel_push_count": 0, "selected_channel_codes": []}

    await _patch_provider(monkeypatch, "hotelrunner", [("HR-DLX", "11")], _bulk)
    out = await channel_rate_apply.apply_rate_to_channel(USER, "Deluxe", "2099-01-01", 2400)
    assert out["state"] == "saved_locally"


async def test_rate_manager_refusal_is_reported_not_raised(monkeypatch):
    async def _bulk(request, user, **_kw):
        raise HTTPException(409, detail="HotelRunner yalnız taban fiyat kabul eder.")

    await _patch_provider(monkeypatch, "hotelrunner", [("HR-DLX", "11")], _bulk)
    out = await channel_rate_apply.apply_rate_to_channel(USER, "Deluxe", "2099-01-01", 2400, ["booking"])
    assert out["state"] == "blocked"
    assert "taban fiyat" in out["message"]


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    async def to_list(self, _n):
        return list(self.rows)


class _Recs:
    def __init__(self, rows):
        self.rows = rows
        self.updates = []

    def find(self, _query, _projection=None):
        return _Cursor(self.rows)

    async def update_one(self, query, update):
        self.updates.append((query, update))


class _Inserts:
    def __init__(self):
        self.docs = []

    async def insert_one(self, doc):
        self.docs.append(doc)


@pytest.mark.asyncio
async def test_bulk_apply_marks_only_what_reached_the_calendar(monkeypatch):
    recs = _Recs([
        {"id": "a", "date": "2099-01-01", "room_type": "Deluxe", "current_rate": 2000, "suggested_rate": 2400},
        {"id": "b", "date": "2099-01-01", "room_type": "Suite", "current_rate": 5000, "suggested_rate": 5500},
    ])
    adjustments = _Inserts()
    monkeypatch.setattr(pricing_strategy, "db", SimpleNamespace(rms_pricing_recommendations=recs, rms_price_adjustments=adjustments))

    async def _apply(user, room_type, date, rate, channel_codes=None):
        if room_type == "Deluxe":
            return {"state": "queued", "message": "Kanal yöneticisine gönderim kuyruğa alındı."}
        return {"state": "not_mapped", "message": "Suite oda tipi kanal yöneticisindeki bir odayla eşleşmemiş."}

    monkeypatch.setattr(pricing_strategy.channel_rate_push, "apply_rate_to_channel", _apply)

    out = await pricing_strategy.apply_all_recommendations(
        request=pricing_strategy.ApplyRecommendationsRequest(apply_confirmed=True), current_user=USER,
    )

    assert out["applied_count"] == 1 and out["not_applied_count"] == 1
    assert out["channel_summary"] == {"queued": 1, "not_mapped": 1}
    assert [query["id"] for query, _ in recs.updates] == ["a"]
    assert [doc["recommendation_id"] for doc in adjustments.docs] == ["a"]
    assert "Suite" in out["message"]


class _Suggestions:
    def __init__(self, doc):
        self.doc = doc
        self.updates = []

    async def find_one(self, _query):
        return dict(self.doc)

    async def update_one(self, query, update):
        self.updates.append((query, update))


class _Rooms:
    def __init__(self):
        self.calls = []

    async def update_many(self, *args, **kwargs):
        self.calls.append(args)


@pytest.mark.asyncio
async def test_rms_suggestion_applies_to_its_own_date_only(monkeypatch):
    from domains.guest.experience_router import rms

    suggestions = _Suggestions({"id": "s1", "status": "pending", "date": "2099-01-01", "room_type": "Deluxe",
                                "current_rate": 2000, "suggested_rate": 2400})
    rooms = _Rooms()
    monkeypatch.setattr(rms, "db", SimpleNamespace(rms_suggestions=suggestions, rooms=rooms))
    pushed = []

    async def _apply(user, room_type, date, rate, channel_codes=None):
        pushed.append((room_type, date, rate))
        return {"state": "queued", "message": "Kanal yöneticisine gönderim kuyruğa alındı."}

    async def _audit(**_kwargs):
        return None

    monkeypatch.setattr(rms.channel_rate_push, "apply_rate_to_channel", _apply)
    monkeypatch.setattr(rms, "create_audit_log", _audit)

    out = await rms.apply_rms_suggestion("s1", current_user=USER)

    assert pushed == [("Deluxe", "2099-01-01", 2400)]
    assert rooms.calls == []  # base price for every date is no longer overwritten
    assert out["channel"]["state"] == "queued"
    assert suggestions.updates[0][0] == {"id": "s1", "tenant_id": "t1"}


@pytest.mark.asyncio
async def test_rms_suggestion_that_cannot_reach_a_channel_stays_pending(monkeypatch):
    from domains.guest.experience_router import rms

    suggestions = _Suggestions({"id": "s1", "status": "pending", "date": "2099-01-01", "room_type": "Deluxe",
                                "current_rate": 2000, "suggested_rate": 2400})
    monkeypatch.setattr(rms, "db", SimpleNamespace(rms_suggestions=suggestions, rooms=_Rooms()))

    async def _apply(*_args, **_kwargs):
        return {"state": "multiple_rate_plans", "message": "Deluxe birden fazla fiyat planıyla satılıyor."}

    monkeypatch.setattr(rms.channel_rate_push, "apply_rate_to_channel", _apply)

    with pytest.raises(HTTPException) as exc:
        await rms.apply_rms_suggestion("s1", current_user=USER)

    assert exc.value.status_code == 409
    assert suggestions.updates == []
