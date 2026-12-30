"""A projected document without its optional field is ``{}``, not "not found"."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
async def test_first_collection_opens_folio_for_booking_without_currency(monkeypatch):
    from domains.pms import frontdesk_router as router

    db = SimpleNamespace(
        folios=SimpleNamespace(find_one=AsyncMock(return_value=None), insert_one=AsyncMock()),
        bookings=SimpleNamespace(find_one=AsyncMock(return_value={})),
    )
    monkeypatch.setattr(router, "db", db)
    monkeypatch.setattr(router, "generate_folio_number", AsyncMock(return_value="F-1"))

    folio = await router._ensure_open_folio("t1", "b1", "g1")

    assert folio["booking_id"] == "b1"
    assert folio["currency"] == "TRY"
    db.folios.insert_one.assert_awaited_once()


@pytest.mark.asyncio
async def test_unknown_booking_is_still_refused(monkeypatch):
    from fastapi import HTTPException

    from domains.pms import frontdesk_router as router

    db = SimpleNamespace(
        folios=SimpleNamespace(find_one=AsyncMock(return_value=None), insert_one=AsyncMock()),
        bookings=SimpleNamespace(find_one=AsyncMock(return_value=None)),
    )
    monkeypatch.setattr(router, "db", db)
    with pytest.raises(HTTPException) as error:
        await router._ensure_open_folio("t1", "yok", None)
    assert error.value.status_code == 404
    db.folios.insert_one.assert_not_awaited()


@pytest.mark.asyncio
async def test_first_tag_and_note_can_be_added(monkeypatch):
    from domains.guest.experience_router import crm_guest

    guests = SimpleNamespace(find_one=AsyncMock(return_value={}), update_one=AsyncMock(return_value=SimpleNamespace(matched_count=1)))
    monkeypatch.setattr(crm_guest, "db", SimpleNamespace(guests=guests))
    user = SimpleNamespace(tenant_id="t1", name="Personel")

    await crm_guest.add_guest_tag("g1", "vip", user, None)
    assert guests.update_one.await_args.args[1] == {"$set": {"tags": ["vip"]}}
    await crm_guest.add_guest_note("g1", "Sessiz oda", user, None)
    assert guests.update_one.await_args.args[1]["$set"]["notes"][0]["text"] == "Sessiz oda"
