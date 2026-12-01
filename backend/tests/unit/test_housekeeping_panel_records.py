from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from domains.pms.pos_router import housekeeping


class Cursor:
    def __init__(self, records):
        self.records = records

    def sort(self, *_args):
        return self

    def limit(self, count):
        return Cursor(self.records[:count])

    async def __aiter__(self):
        for record in self.records:
            yield record


@pytest.fixture(autouse=True)
def authenticated_housekeeper(monkeypatch):
    async def current_user(_credentials):
        return SimpleNamespace(tenant_id="hotel-a")

    monkeypatch.setattr(housekeeping, "get_current_user", current_user)


@pytest.mark.asyncio
async def test_lost_found_displays_legacy_and_current_records(monkeypatch):
    def find(query):
        assert query == {"tenant_id": "hotel-a"}
        return Cursor([
            {"id": "old", "found_date": "2026-11-10", "item_name": "Şemsiye", "found_location": "Lobi"},
            {"id": "current", "found_date": datetime(2026, 11, 11, 8, tzinfo=UTC),
             "item_description": "Anahtarlık", "location_found": "Kat 1"},
        ])

    monkeypatch.setattr(housekeeping, "db", SimpleNamespace(lost_found=SimpleNamespace(find=find)))
    items = (await housekeeping.get_lost_found_items(credentials=None))["items"]
    assert [(row["item_description"], row["location_found"], row["found_date"]) for row in items] == [
        ("Şemsiye", "Lobi", "2026-11-10"),
        ("Anahtarlık", "Kat 1", "2026-11-11T08:00:00+00:00"),
    ]


@pytest.mark.asyncio
async def test_task_assignments_read_both_timestamp_formats(monkeypatch):
    def find(query):
        assert query["tenant_id"] == "hotel-a"
        if isinstance(query["assigned_to"], dict):
            return Cursor([{"assigned_to": "Deniz"}])

        date_candidates = query["$and"][0]["$or"]
        assert isinstance(date_candidates[0]["created_at"]["$gte"], datetime)
        assert isinstance(date_candidates[1]["created_at"]["$gte"], str)
        return Cursor([
            {"id": "assigned", "room_id": "room-a", "status": "in_progress", "started_at": "2026-11-10T08:00:00Z"},
        ])

    async def find_room(query):
        assert query["tenant_id"] == "hotel-a"
        return {"room_number": "101", "floor": 1}

    monkeypatch.setattr(housekeeping, "db", SimpleNamespace(
        housekeeping_tasks=SimpleNamespace(find=find),
        rooms=SimpleNamespace(find_one=find_room),
    ))
    board = await housekeeping.get_task_assignments("2026-11-10", credentials=None)
    assert board["assignments"][0]["tasks"][0]["started_at"] == "2026-11-10T08:00:00Z"
    assert board["total_tasks"] == 1
