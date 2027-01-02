"""A self-registered guest finds their own stays, in every hotel, and nobody else's."""

import asyncio
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

import core.guest_portal as portal
from core.tenant_db import clear_tenant_context, get_current_tenant_id
from domains.guest import checkin_router, operations_router
from domains.guest.experience_router import guest_app
from models.enums import UserRole
from models.schemas import User

EMAIL = "misafir@example.com"


def guest_user(**extra):
    return User(**{"id": "u1", "tenant_id": None, "email": EMAIL, "name": "Ada", "role": UserRole.GUEST, "email_verified": True, **extra})


@pytest.fixture
async def db(monkeypatch):
    uri = os.getenv("POS_TEST_MONGO_URI")
    if not uri:
        pytest.fail("POS_TEST_MONGO_URI is required")
    client = AsyncIOMotorClient(uri)
    database = client[f"guest_portal_{uuid4().hex[:10]}"]
    monkeypatch.setattr(portal, "get_system_db", lambda: database)
    monkeypatch.setattr("core.tenant_db.get_system_db", lambda: database)
    for module in (operations_router, guest_app, checkin_router):
        monkeypatch.setattr(module, "db", database)
    await database.tenants.insert_many([
        {"id": "a", "property_name": "Otel A", "plan": "enterprise"}, {"id": "b", "property_name": "Otel B"},
        {"id": "closed", "property_name": "Kapalı", "is_active": False}])
    await database.guests.insert_many([
        {"id": "ga", "tenant_id": "a", "email": EMAIL, "name": "Ada"}, {"id": "gb", "tenant_id": "b", "email": EMAIL, "name": "Ada"},
        {"id": "gc", "tenant_id": "closed", "email": EMAIL}, {"id": "gx", "tenant_id": "a", "email": "baska@example.com"}])
    stay = {"room_id": "r1", "adults": 2}
    await database.bookings.insert_many([
        {"id": "past", "tenant_id": "a", "guest_id": "ga", "status": "checked_out", "check_in": "2020-01-01", "check_out": "2020-01-03", **stay},
        {"id": "cancelled", "tenant_id": "a", "guest_id": "ga", "status": "cancelled", "check_in": "2099-03-01", "check_out": "2099-03-03", **stay},
        {"id": "next", "tenant_id": "b", "guest_id": "gb", "status": "confirmed", "check_in": "2099-01-01", "check_out": "2099-01-03", **stay},
        {"id": "late", "tenant_id": "a", "guest_id": "ga", "status": "confirmed", "check_in": "2099-02-01", "check_out": "2099-02-03", **stay},
        {"id": "hidden", "tenant_id": "closed", "guest_id": "gc", "status": "confirmed", "check_in": "2099-01-01", "check_out": "2099-01-02", **stay},
        {"id": "other", "tenant_id": "a", "guest_id": "gx", "status": "checked_in", "check_in": "2099-01-01", "check_out": "2099-01-02", **stay}])
    await database.rooms.insert_one({"id": "r1", "tenant_id": "a", "room_number": "101"})
    await database.users.insert_one({"id": "u1", "tenant_id": None, "role": "guest", "email": EMAIL})
    try:
        yield database
    finally:
        clear_tenant_context()
        await client.drop_database(database.name)
        client.close()


async def test_lists_own_stays_in_every_hotel_and_opens_the_nearest(db):
    user = guest_user()
    result = await guest_app.get_guest_bookings(user)
    assert [b["id"] for b in result["active_bookings"]] == ["next", "late"]
    assert {b["id"] for b in result["past_bookings"]} == {"past", "cancelled"}
    assert result["hotel_id"] == "b"
    stored = await db.users.find_one({"id": "u1"})
    # The account must not turn into one of the hotel's users.
    assert (stored["tenant_id"], stored["portal_hotel_id"]) == (None, "b")


async def test_other_hotels_open_only_with_a_stay_there(db):
    cards = await operations_router.browse_hotels(guest_user())
    assert {card["id"] for card in cards} == {"a", "b"}
    assert all("plan" not in card for card in cards)
    assert (await operations_router.open_guest_hotel("a", guest_user()))["hotel_id"] == "a"
    for hotel in ("closed", "nowhere"):
        with pytest.raises(HTTPException) as refused:
            await operations_router.open_guest_hotel(hotel, guest_user())
        assert refused.value.status_code == 404


async def test_unproven_address_finds_nothing(db):
    user = guest_user(email_verified=False)
    assert (await guest_app.get_guest_bookings(user))["active_bookings"] == []
    with pytest.raises(HTTPException):
        await operations_router.open_guest_hotel("a", user)


async def test_actions_need_the_guests_own_booking(db):
    user = guest_user(tenant_id="a")
    for call in (
        lambda: operations_router.get_room_service_requests("other", user),
        lambda: operations_router.get_upsell_offers_v2("other", user),
        lambda: operations_router.get_purchased_upsells("other", user),
        lambda: operations_router.purchase_upsell("other", {"offer_id": "x"}, user),
        lambda: operations_router.guest_request_cleaning(SimpleNamespace(booking_id="other", type="regular", notes="", room_number=None), user),
        lambda: checkin_router.get_online_checkin_status("other", user),
        lambda: guest_app.get_guest_requests("other", user),
    ):
        with pytest.raises(HTTPException) as refused:
            await call()
        assert refused.value.status_code in (403, 404)


async def test_request_reaches_the_department_and_its_answer_comes_back(db):
    user = guest_user(tenant_id="a")
    with pytest.raises(HTTPException) as early:
        await guest_app.create_guest_request("late", "housekeeping", "Havlu", "normal", user)
    assert early.value.status_code == 409
    await db.bookings.update_one({"id": "late"}, {"$set": {"status": "checked_in"}})
    await guest_app.create_guest_request("late", "housekeeping", "Havlu", "normal", user)
    task = await db.staff_tasks.find_one({"tenant_id": "a"})
    assert (task["department"], task["room_number"]) == ("housekeeping", "101")
    await db.staff_tasks.update_one({"id": task["id"]}, {"$set": {"status": "completed"}})
    sent = (await guest_app.get_guest_requests("late", user))["requests"]
    assert [(r["description"], r["status"]) for r in sent] == [("Havlu", "completed")]


async def test_messages_meet_reception_in_its_own_inbox(db, monkeypatch):
    from domains.guest.messaging import guest_requests, guest_requests_router
    from routers import guest_messaging

    monkeypatch.setattr(guest_messaging, "_db", db)
    monkeypatch.setattr(guest_requests, "raw_db", db)
    monkeypatch.setattr(guest_requests_router, "raw_db", db)
    monkeypatch.setattr("services.expo_push.fire_and_forget_expo_push", lambda *_a, **_k: None)
    user, desk = guest_user(tenant_id="a"), SimpleNamespace(id="s1", name="Resepsiyon", tenant_id="a", role="front_desk")
    body = guest_messaging.SendMessageRequest(booking_id="late", message="Geç çıkış olur mu?")
    with pytest.raises(HTTPException) as early:
        await guest_messaging.send_guest_message(body, user)
    assert early.value.status_code == 409
    await db.bookings.update_one({"id": "late"}, {"$set": {"status": "checked_in"}})
    await guest_messaging.send_guest_message(body, user)
    assert [t["last_body"] for t in await guest_requests.list_threads_for_staff("a")] == ["Geç çıkış olur mu?"]
    await guest_requests_router.reply_guest_request_thread("r1", guest_requests_router.ReplyBody(message="Saat 14 uygun"), desk)
    seen = await guest_messaging.get_guest_messages("late", user)
    assert [m["message"] for m in seen["conversations"][0]["messages"]] == ["Saat 14 uygun", "Geç çıkış olur mu?"]
    assert seen["unread_total"] == 1
    await guest_messaging.mark_all_read("late", user)
    assert (await guest_messaging.get_unread_count(user))["unread_count"] == 0
    stranger = guest_user(tenant_id="a", email="yabanci@example.com")
    assert (await guest_messaging.get_guest_messages(None, stranger))["conversations"] == []


async def test_an_extra_is_requested_not_charged(db):
    await db.bookings.update_one({"id": "late"}, {"$set": {"status": "checked_in"}})
    await db.folios.insert_one({"id": "f1", "tenant_id": "a", "booking_id": "late", "status": "open"})
    await db.upsell_products.insert_one({"id": "p1", "tenant_id": "a", "name": "Geç çıkış", "price": 50, "currency": "TRY"})
    await operations_router.purchase_upsell("late", {"offer_id": "p1"}, guest_user(tenant_id="a"))
    assert await db.folio_charges.count_documents({}) == 0
    assert (await db.purchased_upsells.find_one({}))["status"] == "requested"
    assert "50.00 TRY" in (await db.staff_tasks.find_one({}))["description"]


async def test_reception_answers_an_extra_and_the_guest_sees_it(db, monkeypatch):
    from domains.guest.experience_router import upsell

    def currency(*_a, **_k):
        return _value(("TRY", "tenant"))

    monkeypatch.setattr(upsell, "db", db)
    monkeypatch.setattr(upsell, "get_tenant_currency", currency)
    monkeypatch.setattr(operations_router, "get_tenant_currency", currency)
    monkeypatch.setattr(upsell, "create_audit_log", lambda **_k: _value(None))
    desk = SimpleNamespace(id="s1", email="s@example.com", tenant_id="a", role=UserRole.FRONT_DESK)
    guest = guest_user(tenant_id="a")
    form = {"name": "Transfer", "price": 1200, "tax_rate": 0.1, "category": "transfer"}
    for wrong in ({"price": 0}, {"price": 1.234}, {"tax_rate": 20}, {"category": "room"}, {"name": " "}):
        with pytest.raises(ValueError):
            upsell.ExtraService(**{**form, **wrong})
    extra = await upsell.create_extra_service(upsell.ExtraService(**form), desk, None)
    await db.upsell_products.insert_one({"id": "eur", "tenant_id": "a", "name": "Euro", "price": 5, "currency": "EUR"})
    assert [o["id"] for o in (await operations_router.get_upsell_offers_v2("late", guest))["offers"]] == [extra["id"]]
    with pytest.raises(HTTPException) as ended:
        await operations_router.purchase_upsell("past", {"offer_id": extra["id"]}, guest)
    assert ended.value.status_code == 409

    # A double tap is one request; reception sees it with its tax and group.
    await asyncio.gather(*(operations_router.purchase_upsell("late", {"offer_id": extra["id"]}, guest) for _ in range(5)))
    [offer] = await db.upsell_offers.find({}).to_list(10)
    assert (offer["price"], offer["tax_rate"], offer["service_category"], offer["room_number"]) == (1200, 0.1, "transfer", "101")
    await upsell.update_upsell_offer(offer["id"], "rejected", desk, None)
    assert (await db.staff_tasks.find_one({}))["status"] == "completed"
    assert [i["status"] for i in (await operations_router.get_purchased_upsells("late", guest))["items"]] == ["rejected"]

    # After an answer the guest may ask again; a withdrawn service cannot be asked for.
    await operations_router.purchase_upsell("late", {"offer_id": extra["id"]}, guest)
    assert await db.upsell_offers.count_documents({"status": "pending"}) == 1
    await upsell.update_extra_service(extra["id"], upsell.ExtraService(**form, is_active=False), desk, None)
    assert (await operations_router.get_upsell_offers_v2("late", guest))["offers"] == []


async def _value(value):
    return value


async def test_loyalty_opens_for_the_hotel_being_viewed(db):
    await db.guests.update_one({"id": "ga"}, {"$set": {"loyalty_points": 120}})
    assert (await guest_app.get_guest_loyalty(guest_user(tenant_id="a")))["total_points"] == 120


def test_chosen_hotel_applies_per_request_but_not_to_the_account():
    try:
        user = guest_user()
        portal.scope_to_portal_hotel(user, {"portal_hotel_id": "a"}, "/api/auth/change-password")
        assert user.tenant_id is None
        portal.scope_to_portal_hotel(user, {"portal_hotel_id": "a"}, "/api/guest/bookings")
        assert (user.tenant_id, get_current_tenant_id()) == ("a", "a")
        for other in (guest_user(email_verified=False), guest_user(role=UserRole.ADMIN)):
            portal.scope_to_portal_hotel(other, {"portal_hotel_id": "a"}, "/api/guest/bookings")
            assert other.tenant_id is None
    finally:
        clear_tenant_context()


def test_in_house_hotel_comes_first():
    stays = [
        {"tenant_id": "past", "status": "checked_out", "check_in": "2027-01-01", "check_out": "2027-01-02"},
        {"tenant_id": "soon", "status": "confirmed", "check_in": "2027-03-01", "check_out": "2027-03-02"},
        {"tenant_id": "now", "status": "checked_in", "check_in": "2027-02-01", "check_out": "2027-02-09"},
    ]
    assert portal.preferred_hotel(stays, "2027-02-02") == "now"
    assert portal.preferred_hotel(stays[:2], "2027-02-02") == "soon"
    assert portal.preferred_hotel(stays[:1], "2027-02-02") == "past"
    assert portal.preferred_hotel([]) is None


async def test_loyalty_shows_only_what_the_hotel_defined(db):
    viewer = guest_user(tenant_id="a")
    empty = await guest_app.get_guest_loyalty(viewer)
    assert empty["loyalty_programs"] == empty["upcoming_rewards"] == [] and empty["global_tier"] is None

    await db.loyalty_members.insert_one({"id": "m", "tenant_id": "a", "guest_id": "ga", "tier_id": "t1", "tier_name": "Gümüş",
        "points_balance": 300, "points_lifetime": 900})
    await db.loyalty_tiers.insert_many([
        {"id": "t1", "tenant_id": "a", "name": "Gümüş", "min_points": 500, "benefits": ["Geç çıkış"]},
        {"id": "t2", "tenant_id": "a", "name": "Altın", "min_points": 1500, "benefits": []},
    ])
    await db.loyalty_rewards.insert_many([
        {"id": "r1", "tenant_id": "a", "name": "Spa indirimi", "points_cost": 500, "active": True, "stock": None},
        {"id": "r2", "tenant_id": "a", "name": "Tükendi", "points_cost": 100, "active": True, "stock": 0},
        {"id": "r3", "tenant_id": "b", "name": "Başka otel", "points_cost": 100, "active": True},
    ])
    data = await guest_app.get_guest_loyalty(viewer)
    program = data["loyalty_programs"][0]
    assert (data["total_points"], program["tier"], program["next_tier"], program["points_to_next_tier"]) == (300, "Gümüş", "Altın", 600)
    assert program["tier_benefits"] == ["Geç çıkış"]
    assert data["upcoming_rewards"] == [{"name": "Spa indirimi", "points_required": 500, "points_remaining": 200}]


async def test_late_checkout_is_priced_by_the_hotel_and_reaches_reception(db, monkeypatch):
    from fastapi import HTTPException

    from routers import early_late_pricing

    monkeypatch.setattr(early_late_pricing, "db", db)
    viewer = guest_user(tenant_id="a")
    stay = await db.bookings.find_one({"tenant_id": "a", "guest_id": "ga"})
    await db.bookings.update_one({"id": stay["id"]}, {"$set": {"status": "checked_in", "total_amount": 1000, "currency": "TRY",
        "check_in": "2026-11-12", "check_out": "2026-11-14"}})
    await db.staff_tasks.delete_many({})
    ask = guest_app.EarlyLateRequest
    quote = await guest_app.guest_early_late(stay["id"], ask(direction="late_checkout", hour=23), viewer)
    assert quote["amount"] >= 0 and await db.staff_tasks.count_documents({}) == 0
    sent = await guest_app.guest_early_late(stay["id"], ask(direction="late_checkout", hour=23, submit=True), viewer)
    task = await db.staff_tasks.find_one({})
    assert sent["success"] and task["department"] == "frontdesk" and "23:00" in task["description"]
    with pytest.raises(HTTPException) as arrived:
        await guest_app.guest_early_late(stay["id"], ask(direction="early_checkin", hour=8), viewer)
    assert arrived.value.status_code == 409
