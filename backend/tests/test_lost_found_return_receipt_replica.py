from datetime import datetime

import pytest
from fastapi import HTTPException

from routers.hotel_services_pkg import wakeup_lostfound as lost
from tests.test_department_live_folio_acceptance import actor
from tests.test_pos_final_consistency_replica import db  # noqa: F401


@pytest.mark.asyncio
async def test_return_receipt_is_attributed_persisted_and_retry_safe(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(lost, "db", db)
    user = actor()
    await db.lost_found.insert_one({"id": "umbrella", "tenant_id": "t", "status": "stored"})
    request = lost.LostFoundUpdate(status="returned", claimed_by="  Demo recipient  ")
    with pytest.raises(HTTPException, match="eşleşmesini"):
        await lost.update_lost_found_item("umbrella", request, user)
    await lost.update_lost_found_item("umbrella", lost.LostFoundUpdate(status="claimed"), user)
    with pytest.raises(HTTPException, match="eşleşmesini"):
        await lost.update_lost_found_item("umbrella", request, user)
    await lost.match_guest_to_item("umbrella", guest_name="Demo owner", current_user=user)
    with pytest.raises(HTTPException, match="adını girin"):
        await lost.update_lost_found_item("umbrella", lost.LostFoundUpdate(status="returned"), user)
    saved = (await lost.update_lost_found_item("umbrella", request, user))["item"]
    receipt = saved["return_receipt"]
    assert saved["status"] == "returned"
    assert (receipt["recipient"], receipt["recorded_by"], receipt["recorded_by_id"]) == ("Demo recipient", user.name, user.id)
    assert datetime.fromisoformat(receipt["returned_at"]).utcoffset().total_seconds() == 0
    assert (await lost.update_lost_found_item("umbrella", request, user))["item"] == saved
    for change in [lost.LostFoundUpdate(status="stored"), lost.LostFoundUpdate(status="returned", claimed_by="Other")]:
        with pytest.raises(HTTPException, match="teslim kaydını"):
            await lost.update_lost_found_item("umbrella", change, user)
    assert (await db.lost_found.find_one({"id": "umbrella"}))["return_receipt"] == receipt
    await db.lost_found.insert_one({"id": "old", "tenant_id": "t", "status": "returned", "guest_name": "Demo owner"})
    with pytest.raises(HTTPException, match="teslim kaydını"):
        await lost.update_lost_found_item("old", request, user)
    assert "return_receipt" not in await db.lost_found.find_one({"id": "old"})
