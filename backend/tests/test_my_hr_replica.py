"""Own leave and advance requests, and unused leave at new year."""

import os
import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from models.enums import UserRole


@pytest.fixture
async def world(monkeypatch):
    uri = os.environ.get("POS_TEST_MONGO_URI")
    if not uri:
        pytest.fail("POS_TEST_MONGO_URI (local replica set) is required")
    client = AsyncIOMotorClient(uri)
    name = f"myhr_{uuid.uuid4().hex[:10]}"
    db = client[name]
    import core.tenant_currency as currency
    import routers.my_hr as mine
    from domains.hr import router as hr

    async def lira(_tenant):
        return "TRY", "₺"

    monkeypatch.setattr(hr, "db", db)
    monkeypatch.setattr(currency, "get_tenant_currency", lira)
    yield mine, hr, db
    await client.drop_database(name)
    client.close()


def person(uid, role="waiter", email=None, tenant="h1"):
    return SimpleNamespace(id=uid, tenant_id=tenant, role=UserRole(role), email=email or f"{uid}@h.com", name=uid,
                           username=None, granted_permissions=None, module_scopes=None)


async def staff(db, sid, **extra):
    doc = {"id": sid, "tenant_id": "h1", "name": sid, "active": True, "hire_date": "2020-01-01", **extra}
    await db.staff_members.insert_one(dict(doc))
    return doc


async def test_employee_asks_and_withdraws_leave_for_their_own_record(world):
    mine, hr, db = world
    await staff(db, "rec-ali", email="ali@h.com")
    await staff(db, "rec-veli", email="veli@h.com")
    ali = person("ali")
    own = await mine.own_staff(ali)
    assert own["id"] == "rec-ali"
    made = await mine.request_leave(mine.MyLeaveIn(start_date="2027-03-01", end_date="2027-03-03"), ali, own)
    view = await mine.my_hr(ali, own)
    assert [(x["id"], x["status"]) for x in view["leaves"]] == [(made["leave_id"], "pending")]
    veli = person("veli")
    assert (await mine.my_hr(veli, await mine.own_staff(veli)))["leaves"] == []
    with pytest.raises(HTTPException) as foreign:
        await mine.withdraw_leave(made["leave_id"], veli, await mine.own_staff(veli))
    assert foreign.value.status_code == 404
    await mine.withdraw_leave(made["leave_id"], ali, own)
    with pytest.raises(HTTPException) as again:
        await mine.withdraw_leave(made["leave_id"], ali, own)
    assert again.value.status_code == 409
    # The HR endpoint still refuses somebody else's record.
    with pytest.raises(HTTPException) as other:
        await hr.create_leave_request(hr.LeaveRequestPayload(staff_id="rec-veli", start_date="2027-04-01", end_date="2027-04-01"), ali)
    assert other.value.status_code == 403


async def test_advance_reaches_hr_and_the_answer_reaches_the_employee(world):
    mine, hr, db = world
    await staff(db, "rec-ali", email="ali@h.com")
    await db.users.insert_one({"id": "ik", "tenant_id": "h1", "role": "hr_manager", "is_active": True})
    ali, boss = person("ali"), person("ik", "hr_manager")
    made = await mine.request_advance(mine.MyAdvanceIn(amount=1500, reason="Kira", request_month="2027-01"), ali, await mine.own_staff(ali))
    assert await db.notifications.count_documents({"user_id": "ik", "type": "advance_request"}) == 1
    listed = (await hr.list_advance_requests(None, None, None, boss))["items"]
    assert [(x["staff_name"], x["status"]) for x in listed] == [("rec-ali", "pending")]
    await hr.decide_advance_request(made["id"], hr.AdvanceDecisionPayload(action="approve"), boss)
    assert await db.notifications.count_documents({"user_id": "ali", "type": "advance_approved"}) == 1
    with pytest.raises(HTTPException):
        await hr.decide_advance_request(made["id"], hr.AdvanceDecisionPayload(action="approve"), boss)


async def test_shared_email_and_outsiders_do_not_open_a_record(world):
    mine, _hr, db = world
    await staff(db, "a", email="ortak@h.com")
    await staff(db, "b", email="ortak@h.com")
    with pytest.raises(HTTPException) as unclear:
        await mine.own_staff(person("x", email="ortak@h.com"))
    assert unclear.value.status_code == 404
    with pytest.raises(HTTPException) as guest:
        await mine.own_staff(person("a", "guest"))
    assert guest.value.status_code == 403


async def test_unused_leave_survives_the_new_year(world):
    _mine, hr, db = world
    rec = await staff(db, "s")
    await db.leave_balances.insert_one({"tenant_id": "h1", "staff_id": "s", "year": 2026, "annual_entitlement": 20, "carry_over": 3})
    last = (await hr._leave_balance_view("h1", rec, 2026))["annual"]
    now = (await hr._leave_balance_view("h1", rec, 2027))["annual"]
    assert last["remaining"] == 23
    assert (now["carry_over"], now["carry_over_source"]) == (23, "previous_year")
    await db.leave_balances.insert_one({"tenant_id": "h1", "staff_id": "s", "year": 2027, "annual_entitlement": 20, "carry_over": 5})
    assert (await hr._leave_balance_view("h1", rec, 2027))["annual"]["carry_over"] == 5
    # Without a balance kept last year nothing is invented.
    other = await staff(db, "t")
    assert (await hr._leave_balance_view("h1", other, 2027))["annual"]["carry_over"] == 0
