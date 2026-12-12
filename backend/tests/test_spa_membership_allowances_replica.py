"""SPA/fitness and package limits backed by a disposable MongoDB replica."""
import asyncio
from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from domains.pms.pos_fnb.reservation_store import create
from domains.spa import memberships
from domains.spa.package_allowances import ApplyAllowance, ShareAllowance, allowance_view, apply_allowance, package_record, share_allowance
from tests.test_pos_final_consistency_replica import db  # noqa: F401

DAY = "2026-10-18"


def actor():
    return SimpleNamespace(id="manager", tenant_id="t", role="admin", name="Kabul")


@pytest.mark.asyncio
async def test_membership_freeze_and_two_sessions_claiming_last_visit(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(memberships, "get_system_db", lambda: db)
    await db.guests.insert_one({"tenant_id": "t", "id": "g", "name": "Test Misafiri"})
    body = memberships.MembershipIn(guest_id="g", activity="fitness", start_date=date(2026, 10, 18),
                                     end_date=date(2026, 11, 30), price=1800, currency="TRY", visit_limit=1)
    contract = await memberships.create_membership(body, actor())
    with pytest.raises(HTTPException, match="çakışan üyelik"):
        await memberships.create_membership(body, actor())
    freeze = await memberships.freeze_membership(contract["id"], memberships.FreezeIn(
        from_date=date(2026, 10, 18), to_date=date(2026, 10, 19), reason="Seyahat"), actor())
    assert freeze["effective_end_date"] == "2026-12-02"
    assert freeze["operational_status"] == "frozen"
    with pytest.raises(HTTPException, match="seans hakkı"):
        await memberships.use_membership_visit(contract["id"], memberships.VisitIn(request_id=uuid4()), actor())
    await db.tenant_settings.update_one({"tenant_id": "t"}, {"$set": {"business_date": "2026-10-20"}})
    requests = [memberships.VisitIn(request_id=uuid4()), memberships.VisitIn(request_id=uuid4())]
    results = await asyncio.gather(*(memberships.use_membership_visit(contract["id"], req, actor()) for req in requests),
                                   return_exceptions=True)
    assert sum(isinstance(r, dict) for r in results) == 1
    winner = next(i for i, result in enumerate(results) if isinstance(result, dict))
    assert (await memberships.use_membership_visit(contract["id"], requests[winner], actor()))["replayed"]
    assert await db.spa_membership_visits.count_documents({}) == 1
    history = await memberships.membership_visits(contract["id"], actor())
    assert [visit["business_date"] for visit in history["visits"]] == ["2026-10-20"]
    next_term = body.model_copy(update={"start_date": date(2026, 12, 3), "end_date": date(2026, 12, 31),
                                        "renewed_from": contract["id"]})
    renewal = await memberships.create_membership(next_term, actor())
    assert renewal["renewed_from"] == contract["id"] and renewal["used_visits"] == 0
    with pytest.raises(HTTPException, match="zaten yenilendi"):
        await memberships.create_membership(next_term, actor())


@pytest.mark.asyncio
async def test_share_package_and_charge_only_confirmed_overage_once(db, monkeypatch):  # noqa: F811
    from unittest.mock import AsyncMock

    monkeypatch.setattr("core.audit_chain.append_audit_log", AsyncMock())
    monkeypatch.setattr("core.department_folio.append_audit_log", AsyncMock())
    for collection in ("folio_charges", "spa_package_usage", "spa_locks", "folio_postings"):
        if collection not in await db.list_collection_names():
            await db.create_collection(collection)
    await db.bookings.insert_many([
        {"tenant_id": "t", "id": value, "currency": "TRY", "property_id": property_id, "status": "checked_in",
         "check_in": DAY, "check_out": "2026-10-20", "guest_name": f"Misafir {value}"}
        for value, property_id in (("a", "one"), ("b", "one"), ("other", "two"))
    ])
    await db.folios.insert_one({"tenant_id": "t", "id": "b-window", "booking_id": "b",
                              "currency": "TRY", "status": "open", "folio_type": "guest"})
    await db.spa_dining_package_bookings.insert_one({
        "tenant_id": "t", "id": "pkg", "package_name": "Kabul paketi", "status": "confirmed", "reservation_id": "a",
        "currency": "TRY", "spa_appointment_id": "original-spa", "dining_reservation_id": "original-dining",
        "package_tax": {"lines": [{"department": "dining", "gross": 180, "vat_rate": "10"}]},
    })
    await db.spa_appointments.insert_many([
        {"tenant_id": "t", "id": "original-spa", "status": "no_show", "reservation_id": "a"},
        {"tenant_id": "t", "id": "shared-spa", "status": "scheduled", "reservation_id": "b", "starts_at": DAY},
    ])
    await db.pos_table_reservations.insert_one({"tenant_id": "t", "id": "original-dining", "status": "completed"})
    await db.table_layouts.insert_one({"tenant_id": "t", "id": "table", "outlet_id": "outlet", "table_number": "7"})
    await db.pos_outlets.insert_one({"tenant_id": "t", "id": "outlet", "property_id": "one"})
    table_request = {"outlet_id": "outlet", "table_id": "table", "guest_name": "", "pax": 2, "res_date": DAY, "res_time": "19:00"}
    with pytest.raises(HTTPException, match="uygun konaklama"):
        await create(db, "t", "manager", stay_id="other", **table_request)
    extra = await create(db, "t", "manager", stay_id="b", **table_request)
    assert (extra["reservation_id"], extra["guest_name"]) == ("b", "Misafir b")
    before = await allowance_view(db, "t", await package_record(db, "t", "pkg"), DAY)
    assert {row["service"]: row["unused"] for row in before["rights"]} == {"spa": 1, "dining": 0}
    with pytest.raises(HTTPException, match="aynı tesisteki"):
        await share_allowance(db, "t", "pkg", "manager", ShareAllowance(reservation_id="other"))
    await share_allowance(db, "t", "pkg", "manager", ShareAllowance(reservation_id="b"))
    assert (await apply_allowance(db, "t", "pkg", "manager", ApplyAllowance(
        reservation_id="b", service="spa", source_id="shared-spa", expected_extra=0)))["included"]
    reserved = (await allowance_view(db, "t", await package_record(db, "t", "pkg"), DAY))["rights"][0]
    assert (reserved["state"], reserved["used"], reserved["unused"]) == ("reserved", 0, 0)
    await db.spa_appointments.update_one({"id": "shared-spa"}, {"$set": {"status": "completed"}})
    used = (await allowance_view(db, "t", await package_record(db, "t", "pkg"), DAY))["rights"][0]
    assert (used["state"], used["used"], used["unused"]) == ("used", 1, 0)
    with pytest.raises(HTTPException, match="yeniden kontrol"):
        await apply_allowance(db, "t", "pkg", "manager", ApplyAllowance(
            reservation_id="b", service="dining", source_id=extra["id"], expected_extra=0))
    request = ApplyAllowance(reservation_id="b", service="dining", source_id=extra["id"],
                             expected_extra=180, folio_id="b-window")
    result = await apply_allowance(db, "t", "pkg", "manager", request)
    assert result["extra_amount"] == 180 and result["folio_charge_id"]
    assert (await apply_allowance(db, "t", "pkg", "manager", request))["replayed"]
    assert await db.folio_charges.count_documents({"tenant_id": "t", "folio_id": "b-window", "total": 180}) == 1
