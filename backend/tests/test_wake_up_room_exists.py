from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from routers.hotel_services_pkg import wakeup_lostfound as module


@pytest.mark.asyncio
@pytest.mark.parametrize("room, found", [({"_id": 1}, True), (None, False)])
async def test_wake_up_call_needs_a_real_room(monkeypatch, room, found):
    db = SimpleNamespace(rooms=SimpleNamespace(find_one=AsyncMock(return_value=room)), wake_up_calls=SimpleNamespace(insert_one=AsyncMock()))
    monkeypatch.setattr(module, "db", db)
    monkeypatch.setattr(module, "_ensure_hotel_context", lambda user: None)
    data = module.WakeUpCallCreate(room_number=" 101 ", guest_name="Ada", wake_time="07:00", wake_date="2026-11-12")
    call = module.create_wake_up_call(data, SimpleNamespace(tenant_id="t", name="QA"), None)
    if found:
        await call
        assert db.wake_up_calls.insert_one.await_args.args[0]["room_number"] == "101"
    else:
        with pytest.raises(HTTPException) as caught:
            await call
        assert caught.value.status_code == 404
        db.wake_up_calls.insert_one.assert_not_awaited()
