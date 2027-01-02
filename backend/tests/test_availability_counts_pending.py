"""A pending request already holds its room: the lists must not offer that room again."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from modules.inventory import repository as module


@pytest.mark.asyncio
async def test_pending_bookings_make_the_room_unavailable(monkeypatch):
    seen = []

    class Cursor:
        async def to_list(self, _limit):
            return []

    bookings = SimpleNamespace(find=MagicMock(side_effect=lambda query, *_: seen.append(query) or Cursor()))
    monkeypatch.setattr(module, "db", SimpleNamespace(bookings=bookings))
    repository = next(value for name, value in vars(module).items() if name.endswith("Repository"))()
    await repository.list_overlapping_bookings("t", "2026-11-12", "2026-11-14")
    assert set(seen[0]["status"]["$in"]) == {"pending", "confirmed", "guaranteed", "checked_in"}
