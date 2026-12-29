"""Boş bir otelde spa hizmetleri ve golf sahaları otomatik örnek veriyle dolmamalı.

Pilot otelde kimse tanımlamadığı hizmetleri ya da sahaları gerçek sanmasın diye
liste uçları yalnızca okur; boş tenant için boş liste döner ve hiçbir kayıt yazmaz.
"""

from unittest.mock import AsyncMock, MagicMock, patch

from domains.golf.router import list_courses
from domains.spa.router import list_services
from models.schemas import User


def _user() -> User:
    return User(
        id="u1",
        tenant_id="tenant-empty",
        username="ops",
        name="Ops",
        email="ops@hotel.com",
        hashed_password="xxx",
        role="admin",
        active=True,
    )


class _EmptyCursor:
    def sort(self, *args, **kwargs):
        return self

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


def _db_with(collection_name: str):
    collection = MagicMock()
    collection.find = MagicMock(return_value=_EmptyCursor())
    collection.insert_one = AsyncMock()
    collection.insert_many = AsyncMock()
    db = MagicMock()
    setattr(db, collection_name, collection)
    return db, collection


async def test_spa_services_empty_tenant_returns_empty_without_seeding():
    db, collection = _db_with("spa_services")
    with patch("domains.spa.router.get_system_db", return_value=db), \
         patch("domains.spa.router._ensure_indexes", new_callable=AsyncMock):
        res = await list_services.__wrapped__(current_user=_user())

    assert res == {"services": []}
    collection.insert_one.assert_not_called()
    collection.insert_many.assert_not_called()


async def test_golf_courses_empty_tenant_returns_empty_without_seeding():
    db, collection = _db_with("golf_courses")
    with patch("domains.golf.router.get_system_db", return_value=db), \
         patch("domains.golf.router._ensure_indexes", new_callable=AsyncMock):
        res = await list_courses.__wrapped__(current_user=_user())

    assert res == {"courses": []}
    collection.insert_one.assert_not_called()
    collection.insert_many.assert_not_called()
