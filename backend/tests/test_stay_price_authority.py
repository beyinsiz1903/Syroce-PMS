"""Reception sells nights at the hotel's price; changing the amount needs the rate permission."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from modules.reservations.services import price_authority as authority

BOOKING = {"id": "b", "tenant_id": "t", "room_id": "r", "status": "confirmed", "total_amount": 2000, "contracted_rate": 1000,
           "room_type": "Standard", "check_in": "2026-11-12T00:00:00", "check_out": "2026-11-14T00:00:00"}


def user(role, granted=None):
    return SimpleNamespace(role=role, tenant_id="t", granted_permissions=granted)


def database(last_rate=1000, base_price=1500):
    return SimpleNamespace(
        rooms=SimpleNamespace(find_one=AsyncMock(return_value={"room_type": "Standard", "base_price": base_price})),
        daily_rates=SimpleNamespace(find_one=AsyncMock(return_value={"rate": last_rate})),
    )


def plan(added):
    return [{"date": "2026-11-12", "rate": 1000}, {"date": "2026-11-13", "rate": 1000}, {"date": "2026-11-14", "rate": added}]


@pytest.mark.parametrize("changes", [{"total_amount": 5}, {"contracted_rate": 1}])
def test_reception_cannot_rewrite_the_amount(changes):
    with pytest.raises(HTTPException) as caught:
        authority.authorize_plain_edit(user("front_desk"), BOOKING, changes)
    assert caught.value.status_code == 403
    authority.authorize_plain_edit(user("supervisor"), BOOKING, changes)
    authority.authorize_plain_edit(user("front_desk", ["override_rate"]), BOOKING, changes)


def test_reception_cannot_add_a_free_night_but_may_move_or_edit_the_stay():
    with pytest.raises(HTTPException) as caught:
        authority.authorize_plain_edit(user("front_desk"), BOOKING, {"check_out": "2026-11-15"})
    assert caught.value.status_code == 409
    for changes in ({"check_in": "2026-11-20", "check_out": "2026-11-22"}, {"room_id": "x"}, {"total_amount": 2000.0, "adults": 1}):
        authority.authorize_plain_edit(user("front_desk"), BOOKING, changes)


def test_cancelling_needs_the_cancel_permission():
    with pytest.raises(HTTPException) as caught:
        authority.authorize_plain_edit(user("sales"), BOOKING, {"status": "cancelled"})
    assert caught.value.status_code == 403
    authority.authorize_plain_edit(user("front_desk"), BOOKING, {"status": "cancelled"})


@pytest.mark.asyncio
@pytest.mark.parametrize("published, added, allowed", [(900, 900, True), (900, 899, False), (None, 1000, True), (None, 999, False)])
async def test_reception_extends_at_the_published_or_agreed_price(monkeypatch, published, added, allowed):
    monkeypatch.setattr(authority, "_published_rates", AsyncMock(return_value={"2026-11-14": published} if published else {}))
    call = authority.authorize_stay_rates(database(), user("front_desk"), BOOKING, {"check_out": "2026-11-15"}, plan(added))
    if allowed:
        return await call
    with pytest.raises(HTTPException) as caught:
        await call
    assert caught.value.status_code == 403


@pytest.mark.asyncio
async def test_reception_may_shorten_but_not_extend_a_complimentary_stay(monkeypatch):
    monkeypatch.setattr(authority, "_published_rates", AsyncMock(return_value={}))
    await authority.authorize_stay_rates(database(), user("front_desk"), BOOKING, {"check_out": "2026-11-13"}, plan(1)[:1])
    with pytest.raises(HTTPException):
        await authority.authorize_stay_rates(database(), user("front_desk"), {**BOOKING, "is_complimentary": True}, {"check_out": "2026-11-15"}, plan(0))
    with pytest.raises(HTTPException):
        await authority.authorize_stay_rates(database(), user("sales"), BOOKING, {"check_out": "2026-11-13"}, plan(1)[:1])
