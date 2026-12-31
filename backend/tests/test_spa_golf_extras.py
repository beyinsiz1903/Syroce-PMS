"""Golf rentals, caddies and time-based fees; SPA vouchers, shop and health forms."""

from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from domains.golf import extras
from domains.spa import health_forms, retail, voucher_ledger
from routers import spa_gift_vouchers as vouchers

IST = ZoneInfo("Europe/Istanbul")
USER = SimpleNamespace(tenant_id="hotel", username="op", id="u", name="Operatör")


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def __aiter__(self):
        async def gen():
            for row in self.rows:
                yield row
        return gen()

    async def to_list(self, _n=None):
        return list(self.rows)

    def sort(self, *_a, **_k):
        return self


async def _locked(**kwargs):
    return await kwargs["callback"](None)


# ─── Golf: time-based green fee ─────────────────────────────────
def _rule(**kw):
    base = {"id": "r1", "name": "Sabah", "weekdays": [0, 1, 2, 3, 4], "start_time": "07:00", "end_time": "10:00",
            "mode": "percent", "value": "-20", "priority": 0, "active": True}
    return {**base, **kw}


def test_rule_matches_weekday_and_clock():
    monday_8 = datetime(2027, 1, 4, 8, 0, tzinfo=IST)
    assert extras.rule_matches(_rule(), monday_8)
    assert not extras.rule_matches(_rule(), monday_8.replace(hour=10))
    assert not extras.rule_matches(_rule(), datetime(2027, 1, 9, 8, 0, tzinfo=IST))  # Saturday
    assert not extras.rule_matches(_rule(date_from="2027-02-01"), monday_8)
    assert not extras.rule_matches(_rule(active=False), monday_8)


def test_pick_rule_prefers_priority_then_name():
    at = datetime(2027, 1, 4, 8, 0, tzinfo=IST)
    low = _rule(id="a", name="A", priority=0)
    high = _rule(id="b", name="Z", priority=5, mode="fixed", value="900")
    assert extras.pick_price_rule([low, high], at)["id"] == "b"
    assert extras.pick_price_rule([], at) is None


def test_dynamic_fee_percent_and_fixed():
    assert extras.dynamic_green_fee(1000, None) == Decimal("1000")
    assert extras.dynamic_green_fee(1000, _rule()) == Decimal("800.00")
    assert extras.dynamic_green_fee(1000, _rule(value="25")) == Decimal("1250.00")
    assert extras.dynamic_green_fee(1000, _rule(mode="fixed", value="650")) == Decimal("650")
    assert extras.dynamic_green_fee(1000, _rule(value="-100")) == Decimal("0.00")


def test_price_rule_validation():
    with pytest.raises(ValidationError):
        extras.PriceRuleIn(course_id="c", name="x", start_time="10:00", end_time="09:00", mode="percent", value=10)
    with pytest.raises(ValidationError):
        extras.PriceRuleIn(course_id="c", name="x", weekdays=[7], mode="percent", value=10)
    with pytest.raises(ValidationError):
        extras.PriceRuleIn(course_id="c", name="x", mode="fixed", value=-5)
    ok = extras.PriceRuleIn(course_id="c", name="x", weekdays=[5, 6, 5], start_time="07:30", mode="percent", value=15)
    assert ok.weekdays == [5, 6] and ok.start_time == "07:30"


async def test_apply_price_rules_keeps_member_fee():
    db = SimpleNamespace(golf_price_rules=SimpleNamespace(find=Mock(return_value=Rows([_rule()]))))
    course = {"id": "c", "green_fee": 1000, "member_green_fee": 400}
    priced = await extras.apply_price_rules(db, "hotel", course, datetime(2027, 1, 4, 8, 0, tzinfo=IST))
    assert priced["green_fee"] == 800.0 and priced["member_green_fee"] == 400
    assert priced["price_rule_id"] == "r1" and priced["list_green_fee"] == 1000


# ─── Golf: rentals and caddies ──────────────────────────────────
def test_rental_amounts_split_vat():
    amounts = extras.rental_amounts({"price": "600.00", "vat_rate": "20"}, 2)
    assert amounts == {"gross": 1200.0, "net": 1000.0, "vat": 200.0, "vat_rate": "20"}


def _golf_db(item, rentals=(), caddie=None, booking_status="confirmed"):
    booking = {"id": "b", "tenant_id": "hotel", "tee_time": "2027-01-04T06:00:00+00:00", "course_id": "c",
               "currency": "TRY", "status": booking_status}
    inserted = []

    def find_rentals(query, *_a, **_k):
        rows = [r for r in rentals if all(r.get(k) == v for k, v in query.items() if k not in ("status", "tenant_id"))]
        return Rows(rows)

    return SimpleNamespace(
        client=None,
        golf_tee_bookings=SimpleNamespace(find_one=AsyncMock(return_value=booking)),
        golf_rental_items=SimpleNamespace(find_one=AsyncMock(return_value=item)),
        golf_caddies=SimpleNamespace(find_one=AsyncMock(return_value=caddie)),
        golf_rentals=SimpleNamespace(find_one=AsyncMock(return_value=None), find=Mock(side_effect=find_rentals),
                                     insert_one=AsyncMock(side_effect=lambda doc, **_k: inserted.append(doc))),
    ), inserted


def _golf_setup(monkeypatch, db):
    monkeypatch.setattr(extras, "get_system_db", lambda: db)
    monkeypatch.setattr(extras, "with_resource_locks", _locked)
    monkeypatch.setattr(extras, "require_spa_ops", lambda _u: None)


CLUBS = {"id": "clubs", "name": "Sopa seti", "kind": "club_set", "price": "750.00", "currency": "TRY", "vat_rate": "20",
         "stock": 3, "active": True}
CADDIE = {"id": "cad", "name": "Caddie", "kind": "caddie", "price": "1000.00", "currency": "TRY", "vat_rate": "20",
          "stock": None, "active": True}


async def test_rental_respects_stock(monkeypatch):
    db, inserted = _golf_db(CLUBS, rentals=[{"item_id": "clubs", "tee_time": "2027-01-04T06:00:00+00:00", "quantity": 2}])
    _golf_setup(monkeypatch, db)
    body = extras.RentalIn(item_id="clubs", quantity=2, request_id="00000000-0000-0000-0000-000000000001")
    with pytest.raises(HTTPException, match="yeterli değil") as caught:
        await extras.add_rental("b", body, USER)
    assert caught.value.status_code == 409 and not inserted
    ok = extras.RentalIn(item_id="clubs", quantity=1, request_id="00000000-0000-0000-0000-000000000002")
    row = await extras.add_rental("b", ok, USER)
    assert row["status"] == "open" and row["amount_gross"] == 750.0 and row["amount_vat"] == 125.0


async def test_caddie_cannot_be_double_booked(monkeypatch):
    busy = [{"caddie_id": "ali", "tee_time": "2027-01-04T06:00:00+00:00", "quantity": 1}]
    db, _ = _golf_db(CADDIE, rentals=busy, caddie={"id": "ali", "name": "Ali", "active": True})
    _golf_setup(monkeypatch, db)
    body = extras.RentalIn(item_id="cad", caddie_id="ali", request_id="00000000-0000-0000-0000-000000000003")
    with pytest.raises(HTTPException, match="başka bir grupta"):
        await extras.add_rental("b", body, USER)
    with pytest.raises(HTTPException, match="caddie seçin"):
        await extras.add_rental("b", extras.RentalIn(item_id="cad", request_id="00000000-0000-0000-0000-000000000004"), USER)


async def test_rental_needs_open_tee_booking(monkeypatch):
    db, _ = _golf_db(CLUBS, booking_status="completed")
    _golf_setup(monkeypatch, db)
    body = extras.RentalIn(item_id="clubs", request_id="00000000-0000-0000-0000-000000000005")
    with pytest.raises(HTTPException, match="onaylı veya giriş"):
        await extras.add_rental("b", body, USER)


# ─── Golf: rentals on the guest's room account ──────────────────
def _stay(stay_id="r1", **kw):
    return {"id": stay_id, "tenant_id": "hotel", "status": "checked_in", "currency": "TRY", "room_number": "101",
            "booking_number": "SYR-1", "guest_id": "g1", **kw}


def _folio(folio_id="f1", stay_id="r1", **kw):
    return {"id": folio_id, "tenant_id": "hotel", "booking_id": stay_id, "status": "open", "currency": "TRY",
            "folio_number": folio_id.upper(), "folio_type": "guest", **kw}


def _room_db(stays, folios, **tee):
    """A tee booking for hotel guests, with the stays and folios behind it."""
    db, inserted = _golf_db(CLUBS)
    db.golf_tee_bookings.find_one.return_value.update(tee or {"reservation_id": "r1"})

    def matching(rows):
        def find(query, *_a, **_k):
            def keep(row):
                return all(row.get(k) in v["$in"] if isinstance(v, dict) else row.get(k) == v for k, v in query.items())
            return Rows([row for row in rows if keep(row)])
        return SimpleNamespace(find=Mock(side_effect=find))

    db.bookings, db.folios, db.rooms = matching(stays), matching(folios), matching([])
    return db, inserted


def _rental(n, **kw):
    return extras.RentalIn(item_id="clubs", request_id=f"00000000-0000-0000-0000-0000000001{n:02d}", **kw)


async def test_room_guest_rental_uses_the_only_open_folio(monkeypatch):
    db, inserted = _room_db([_stay()], [_folio(), _folio("old", status="closed")])
    _golf_setup(monkeypatch, db)
    row = await extras.add_rental("b", _rental(1, reservation_id="r1"), USER)
    assert (row["reservation_id"], row["folio_id"], row["status"]) == ("r1", "f1", "open")
    assert len(inserted) == 1


async def test_room_guest_with_two_folios_must_choose(monkeypatch):
    db, inserted = _room_db([_stay()], [_folio(), _folio("f2")])
    _golf_setup(monkeypatch, db)
    with pytest.raises(HTTPException, match="birden fazla açık folyo") as caught:
        await extras.add_rental("b", _rental(2, reservation_id="r1"), USER)
    assert caught.value.status_code == 409 and not inserted
    row = await extras.add_rental("b", _rental(3, reservation_id="r1", folio_id="f2"), USER)
    assert row["folio_id"] == "f2"


@pytest.mark.parametrize(("stays", "folios", "chosen"), [
    ([_stay()], [], {}),
    ([_stay()], [_folio(status="closed")], {"folio_id": "f1"}),
    ([_stay()], [_folio(currency="EUR")], {"folio_id": "f1"}),
    ([_stay(status="checked_out")], [_folio()], {"folio_id": "f1"}),
    ([_stay(folio_merged_to="r9")], [_folio()], {"folio_id": "f1"}),
    ([_stay(), _stay("r2")], [_folio(), _folio("f2", "r2")], {"reservation_id": "r2", "folio_id": "f2"}),
])
async def test_rental_never_goes_to_an_account_that_cannot_take_it(monkeypatch, stays, folios, chosen):
    db, inserted = _room_db(stays, folios)
    _golf_setup(monkeypatch, db)
    with pytest.raises(HTTPException, match="oda hesabı") as caught:
        await extras.add_rental("b", _rental(4, **{"reservation_id": "r1", **chosen}), USER)
    assert caught.value.status_code == 409 and not inserted


async def test_folio_without_reservation_is_rejected(monkeypatch):
    db, inserted = _room_db([_stay()], [_folio()])
    _golf_setup(monkeypatch, db)
    with pytest.raises(HTTPException) as caught:
        await extras.add_rental("b", _rental(5, folio_id="f1"), USER)
    assert caught.value.status_code == 422 and not inserted


async def test_walk_in_rental_does_not_look_for_a_room_account(monkeypatch):
    db, _ = _golf_db(CLUBS)
    _golf_setup(monkeypatch, db)
    row = await extras.add_rental("b", _rental(6), USER)
    assert row["reservation_id"] is None and row["folio_id"] is None


async def test_accounts_of_a_group_carry_the_player_names(monkeypatch):
    payers = [{"player_id": "p1", "player_name": "Ada", "reservation_id": "r1", "folio_id": "f1"},
              {"player_id": "p2", "player_name": "Can", "reservation_id": "r2", "folio_id": "f2"}]
    db, _ = _room_db([_stay(), _stay("r2", room_number="102"), _stay("r3")],
                     [_folio(), _folio("f2", "r2"), _folio("f3", "r3"), _folio("firm", folio_type="company")], payer_accounts=payers)
    _golf_setup(monkeypatch, db)
    accounts = (await extras.list_booking_accounts("b", USER))["accounts"]
    assert [(a["folio_id"], a["reservation_id"], a["room_number"], a["player_name"]) for a in accounts] == [
        ("f1", "r1", "101", "Ada"), ("f2", "r2", "102", "Can")]
    row = await extras.add_rental("b", _rental(7, reservation_id="r2", folio_id="f2"), USER)
    assert row["folio_id"] == "f2"


async def test_room_rental_posts_to_the_chosen_folio(monkeypatch):
    rental = {"id": "x", "booking_id": "b", "status": "open", "reservation_id": "r1", "folio_id": "f2", "item_name": "Sopa seti",
              "quantity": 1, "amount_gross": 750.0, "amount_vat": 125.0, "currency": "TRY", "tee_time": "2027-01-04T06:00:00+00:00"}
    db = SimpleNamespace(client=None, golf_rentals=SimpleNamespace(
        find_one=AsyncMock(return_value=rental), update_one=AsyncMock(return_value=SimpleNamespace(modified_count=1))))
    _golf_setup(monkeypatch, db)
    monkeypatch.setattr(extras, "require_finance", lambda _u: None)
    posted = AsyncMock(return_value={"charge": {"id": "ch"}})
    monkeypatch.setattr(extras, "post_source_charge", posted)
    monkeypatch.setattr("core.report_cache.invalidate_financial_report_caches", lambda _tenant: None)
    out = await extras.post_rental("b", "x", USER)
    source = posted.await_args.args[2]
    assert out["posted_to"] == "folio" and (source["booking_id"], source["folio_id"], source["gross"]) == ("r1", "f2", 750.0)


# ─── SPA gift vouchers ──────────────────────────────────────────
def test_voucher_code_and_state():
    code = vouchers.new_code()
    assert code.startswith("SPA-") and len(code) == 14
    assert vouchers.normalize_code(" spa-ab 12 ") == "SPA-AB12"
    row = {"status": "active", "valid_until": "2027-06-30", "balance": "100.00"}
    assert vouchers.voucher_state(row, "2027-01-01") == "active"
    assert vouchers.voucher_state(row, "2027-07-01") == "expired"
    assert vouchers.voucher_state({**row, "balance": "0.00"}, "2027-01-01") == "used"
    assert vouchers.voucher_state({**row, "status": "cancelled"}, "2027-01-01") == "cancelled"


def _voucher_db(voucher, appt):
    updates = []

    async def update(query, change, **_k):
        updates.append((query, change))
        return SimpleNamespace(modified_count=1, matched_count=1)

    return SimpleNamespace(
        client=None,
        spa_gift_vouchers=SimpleNamespace(find_one=AsyncMock(return_value=voucher), update_one=AsyncMock(side_effect=update)),
        spa_appointments=SimpleNamespace(find_one=AsyncMock(return_value=appt), update_one=AsyncMock(side_effect=update)),
    ), updates


VOUCHER = {"id": "v", "tenant_id": "hotel", "code": "SPA-ABCDEFGH23", "balance": "1000.00", "currency": "TRY",
           "status": "active", "valid_until": "2099-01-01", "redemptions": []}
APPT = {"id": "a", "status": "scheduled", "price": 1500, "currency": "TRY"}


def _voucher_setup(monkeypatch, db):
    monkeypatch.setattr(vouchers, "get_system_db", lambda: db)
    monkeypatch.setattr(vouchers, "with_resource_locks", _locked)
    monkeypatch.setattr(vouchers, "require_spa_ops", lambda _u: None)
    monkeypatch.setattr(vouchers, "_today", AsyncMock(return_value="2027-01-04"))


async def test_redeem_reserves_balance(monkeypatch):
    db, updates = _voucher_db(dict(VOUCHER), dict(APPT))
    _voucher_setup(monkeypatch, db)
    body = vouchers.RedeemIn(code="spa-abcdefgh23", appointment_id="a", amount="600", request_id="00000000-0000-0000-0000-00000000000a")
    out = await vouchers.redeem_voucher(body, USER)
    assert out["balance"] == "400.00" and out["status"] == "reserved"
    assert updates[0][1]["$set"]["balance"] == "400.00"
    assert updates[1][1]["$set"]["gift_voucher"]["amount"] == "600.00"


@pytest.mark.parametrize(("voucher", "appt", "amount", "message"), [
    ({}, {}, "1200", "Bakiye yetersiz"),
    ({}, {"price": 300}, "500", "randevu bedelini"),
    ({}, {"charge_to_room": True, "reservation_id": "r"}, "100", "Oda hesabına"),
    ({}, {"status": "completed"}, "100", "açık randevuda"),
    ({"valid_until": "2026-12-31"}, {}, "100", "süresi dolmuş"),
    ({}, {"currency": "EUR"}, "100", "para biriminde"),
])
async def test_redeem_rejections(monkeypatch, voucher, appt, amount, message):
    db, updates = _voucher_db({**VOUCHER, **voucher}, {**APPT, **appt})
    _voucher_setup(monkeypatch, db)
    body = vouchers.RedeemIn(code=VOUCHER["code"], appointment_id="a", amount=amount, request_id="00000000-0000-0000-0000-00000000000b")
    with pytest.raises(HTTPException, match=message):
        await vouchers.redeem_voucher(body, USER)
    assert not updates


async def test_cancelled_appointment_returns_voucher_balance():
    voucher = {**VOUCHER, "balance": "400.00",
               "redemptions": [{"id": "red", "amount": "600.00", "status": "reserved", "request_id": "x", "appointment_id": "a"}]}
    db, updates = _voucher_db(voucher, None)
    appt = {"id": "a", "gift_voucher": {"voucher_id": "v", "redemption_id": "red", "amount": "600.00", "code": "c"}}
    await voucher_ledger.release_for_appointment(db, "hotel", appt, session=None, reason="cancelled")
    query, change = updates[0]
    assert change["$set"]["balance"] == "1000.00" and change["$set"]["redemptions.$.status"] == "released"
    assert query["balance"] == "400.00"
    await voucher_ledger.release_for_appointment(db, "hotel", {"id": "b"}, session=None, reason="cancelled")
    assert len(updates) == 1


def test_voucher_part_is_not_collected_again():
    from domains.spa.finance import settlement_totals

    charge = {"total": 1500.0, "paid_by_gift_voucher": 600.0}
    totals = settlement_totals(charge, [])
    assert totals["gift_voucher"] == 600.0 and totals["outstanding"] == 900.0
    paid = [{"status": "paid", "amount": 900.0}]
    assert settlement_totals(charge, paid)["outstanding"] == 0.0
    refunded = [*paid, {"status": "refunded", "payment_type": "refund", "amount": -100.0}]
    assert settlement_totals(charge, refunded)["outstanding"] == 100.0
    assert settlement_totals({"total": 1500.0}, [])["outstanding"] == 1500.0


def test_voucher_sale_is_try_only():
    body = vouchers.VoucherIn(amount="500", currency="EUR", purchaser_name="Ayşe", payment_method="cash",
                              request_id="00000000-0000-0000-0000-00000000000c")
    assert body.currency == "EUR"
    with pytest.raises(ValidationError):
        vouchers.VoucherIn(amount="0", purchaser_name="Ayşe", payment_method="cash", request_id="00000000-0000-0000-0000-00000000000d")


# ─── SPA shop ───────────────────────────────────────────────────
def test_retail_lines_merge_and_split_vat():
    products = {"oil": {"name": "Masaj yağı", "price": "240.00", "vat_rate": "20", "currency": "TRY"},
                "tea": {"name": "Bitki çayı", "price": "110.00", "vat_rate": "10", "currency": "TRY"}}
    lines = [retail.SaleLine(product_id="oil", quantity=1), retail.SaleLine(product_id="tea", quantity=2),
             retail.SaleLine(product_id="oil", quantity=1)]
    priced = retail.price_lines(products, lines)
    assert retail.merged_lines(lines) == [("oil", 2), ("tea", 2)]
    assert priced["gross"] == 700.0 and priced["vat"] == 100.0 and priced["net"] == 600.0
    by_id = {row["product_id"]: row for row in priced["lines"]}
    assert by_id["oil"]["vat"] == 80.0 and by_id["tea"]["vat"] == 20.0


def test_retail_rejects_mixed_currency():
    products = {"a": {"name": "A", "price": "10", "vat_rate": "20", "currency": "TRY"},
                "b": {"name": "B", "price": "10", "vat_rate": "20", "currency": "EUR"}}
    with pytest.raises(HTTPException, match="para biriminde"):
        retail.price_lines(products, [retail.SaleLine(product_id="a", quantity=1), retail.SaleLine(product_id="b", quantity=1)])


# ─── SPA health form ────────────────────────────────────────────
def test_health_warnings():
    assert not health_forms.has_warnings(health_forms.HealthAnswers().model_dump())
    assert health_forms.has_warnings(health_forms.HealthAnswers(pregnant=True).model_dump())
    assert health_forms.has_warnings(health_forms.HealthAnswers(allergies="Lavanta").model_dump())
    assert not health_forms.has_warnings(health_forms.HealthAnswers(allergies="  ").model_dump())


def test_health_answers_are_sealed(monkeypatch):
    cipher = SimpleNamespace(encrypt_value=lambda v: "enc:" + v[::-1], decrypt_value=lambda v: v[4:][::-1])
    monkeypatch.setattr(health_forms, "_cipher", lambda: cipher)
    answers = health_forms.HealthAnswers(heart_condition=True, medications="Aspirin").model_dump()
    token = health_forms.seal(answers)
    assert "Aspirin" not in token and health_forms.unseal(token) == answers


async def test_form_required_before_start():
    db = SimpleNamespace(spa_settings=SimpleNamespace(find_one=AsyncMock(return_value={"require_health_form": True})),
                         spa_health_forms=SimpleNamespace(find_one=AsyncMock(return_value=None)))
    with pytest.raises(HTTPException, match="sağlık beyan formunu"):
        await health_forms.ensure_form_for_start(db, "hotel", {"id": "a"})
    db.spa_health_forms.find_one = AsyncMock(return_value={"_id": 1})
    await health_forms.ensure_form_for_start(db, "hotel", {"id": "a"})
    db.spa_settings.find_one = AsyncMock(return_value=None)
    db.spa_health_forms.find_one = AsyncMock(return_value=None)
    await health_forms.ensure_form_for_start(db, "hotel", {"id": "a"})


async def test_form_needs_consent(monkeypatch):
    monkeypatch.setattr(health_forms, "require_spa_ops", lambda _u: None)
    monkeypatch.setattr(health_forms, "get_system_db", lambda: SimpleNamespace())
    body = health_forms.HealthFormIn(appointment_id="a", guest_name="Ayşe Yılmaz", answers=health_forms.HealthAnswers(),
                                     consent_accepted=False, consent_version="spa-saglik-v1", signed_name="Ayşe Yılmaz")
    with pytest.raises(HTTPException, match="açık rızası") as caught:
        await health_forms.submit_form(body, USER)
    assert caught.value.status_code == 422
