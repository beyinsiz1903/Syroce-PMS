"""Her şey dahil: board plan rules, server-side quote and zero folio lines."""

import os
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

os.environ.setdefault("JWT_SECRET", "unit-test-secret-key-at-least-32-chars!!")

from domains.pms.pos_extensions import pos_all_inclusive as ai  # noqa: E402
from domains.pms.pos_fnb import checkout_benefits  # noqa: E402
from domains.pms.pos_fnb.folio_lines import checkout_lines  # noqa: E402

IST = ZoneInfo("Europe/Istanbul")
RULE = {
    "id": "r1", "name": "AI bar", "plan_codes": ["AI", "UAI"], "outlet_ids": ["bar"],
    "categories": ["drinks"], "item_ids": [], "excluded_item_ids": ["champagne"],
    "start_time": "10:00", "end_time": "23:00", "require_wristband": False, "active": True,
}
LINES = [
    {"line_id": "l1", "item_id": "beer", "category": "drinks", "item_name": "Bira", "quantity": 2, "unit_price": 100, "total": 200, "tax_rate": 0.2},
    {"line_id": "l2", "item_id": "champagne", "category": "drinks", "item_name": "Şampanya", "quantity": 1, "unit_price": 500, "total": 500, "tax_rate": 0.2},
    {"line_id": "l3", "item_id": "cigar", "category": "retail", "item_name": "Puro", "quantity": 1, "unit_price": 300, "total": 300, "tax_rate": 0.2},
]


def test_rule_validation_normalises_codes_and_times():
    rule = ai.AllInclusiveRule(name="x", plan_codes=["ai", " uai", "AI"], categories=["Drinks"])
    assert rule.plan_codes == ["AI", "UAI"]
    assert rule.categories == ["drinks"]
    with pytest.raises(ValueError):
        ai.AllInclusiveRule(name="x", plan_codes=["A I"])
    with pytest.raises(ValueError):
        ai.AllInclusiveRule(name="x", plan_codes=["AI"], start_time="25:00")


def test_applicable_rules_by_plan_outlet_and_hours():
    noon = datetime(2026, 7, 1, 12, 0, tzinfo=IST)
    assert ai.applicable_rules([RULE], {"meal_plan": "ai"}, "bar", noon) == [RULE]
    assert ai.applicable_rules([RULE], {"rate_plan": "UAI"}, "bar", noon) == [RULE]
    assert ai.applicable_rules([RULE], {"meal_plan": "BB"}, "bar", noon) == []
    assert ai.applicable_rules([RULE], {"meal_plan": "AI"}, "restaurant", noon) == []
    assert ai.applicable_rules([RULE], {"meal_plan": "AI"}, "bar", datetime(2026, 7, 1, 23, 30, tzinfo=IST)) == []
    assert ai.applicable_rules([{**RULE, "active": False}], {"meal_plan": "AI"}, "bar", noon) == []


def test_overnight_window():
    late = {**RULE, "start_time": "22:00", "end_time": "02:00"}
    assert ai.within_hours(datetime(2026, 7, 1, 1, 0, tzinfo=IST), late["start_time"], late["end_time"])
    assert not ai.within_hours(datetime(2026, 7, 1, 12, 0, tzinfo=IST), late["start_time"], late["end_time"])


def test_split_lines_respects_exclusions():
    included, chargeable, used = ai.split_lines([RULE], LINES)
    assert [line["line_id"] for line in included] == ["l1"]
    assert [line["line_id"] for line in chargeable] == ["l2", "l3"]
    assert used == [RULE]


FOOD = {**RULE, "id": "r2", "name": "Z yemek", "categories": ["food"], "excluded_item_ids": [], "outlet_ids": []}
FOOD_LINE = {"line_id": "l4", "item_id": "steak", "category": "food", "item_name": "Et", "quantity": 1, "unit_price": 400, "total": 400, "tax_rate": 0.2}


def test_separate_food_and_drink_rules_both_apply():
    included, chargeable, used = ai.split_lines([RULE, FOOD], [*LINES, FOOD_LINE])
    assert [line["line_id"] for line in included] == ["l1", "l4"]
    assert [line["line_id"] for line in chargeable] == ["l2", "l3"]
    assert used == [RULE, FOOD]


def test_exclusion_beats_another_rules_category_but_not_a_named_item():
    all_drinks = {**RULE, "id": "r3", "excluded_item_ids": []}
    assert ai.covering_rule([RULE, all_drinks], LINES[1]) is None
    named = {**all_drinks, "categories": [], "item_ids": ["champagne"]}
    assert ai.covering_rule([RULE, named], LINES[1]) == named


def _cursor(rows):
    cursor = MagicMock()
    cursor.to_list = AsyncMock(return_value=rows)
    return cursor


def _db(booking, rules):
    rule_coll = MagicMock()
    rule_coll.find.return_value = _cursor(rules)
    return SimpleNamespace(
        hotel_settings=SimpleNamespace(find_one=AsyncMock(return_value={"currency": "TRY", "timezone": "Europe/Istanbul"})),
        bookings=SimpleNamespace(find_one=AsyncMock(return_value=booking)),
        pos_all_inclusive_rules=rule_coll,
    )


ORDER = {"id": "o1", "outlet_id": "bar", "order_items": LINES, "grand_total": 1200, "tax_amount": 200, "effective_tax_amount": 200}


@pytest.fixture
def noon(monkeypatch):
    async def fixed(_db, _tenant, _instant):
        return datetime(2026, 7, 1, 12, 0, tzinfo=IST)

    monkeypatch.setattr("domains.pms.pos_extensions.pos_happy_hour.hotel_local_time", fixed)


@pytest.mark.asyncio
async def test_quote_charges_only_uncovered_lines(noon):
    db = _db({"id": "b1", "meal_plan": "AI"}, [RULE])
    quote = await checkout_benefits.quote_checkout(db, "t", ORDER, {"post_to_folio": True, "booking_id": "b1"})
    assert quote["gross"] == 1200
    assert quote["net"] == 960  # şampanya 600 + puro 360
    assert quote["tax_amount"] == 160
    assert quote["all_inclusive"]["included_line_ids"] == ["l1"]
    assert quote["all_inclusive"]["included_amount"] == 240


@pytest.mark.asyncio
async def test_quote_applies_two_rules_and_asks_wristband_only_when_a_used_rule_needs_it(noon):
    order = {**ORDER, "order_items": [*LINES, FOOD_LINE], "grand_total": 1680, "tax_amount": 280, "effective_tax_amount": 280}
    request = {"post_to_folio": True, "booking_id": "b1"}
    db = _db({"id": "b1", "meal_plan": "AI"}, [RULE, FOOD])
    quote = await checkout_benefits.quote_checkout(db, "t", order, request)
    assert quote["net"] == 960 and quote["all_inclusive"]["included_amount"] == 720
    assert quote["all_inclusive"]["rule_ids"] == ["r1", "r2"]

    db = _db({"id": "b1", "meal_plan": "AI", "all_inclusive_wristband": "W-1"}, [RULE, {**FOOD, "require_wristband": True}])
    with pytest.raises(HTTPException):
        await checkout_benefits.quote_checkout(db, "t", order, request)
    assert (await checkout_benefits.quote_checkout(db, "t", ORDER, request))["net"] == 960


@pytest.mark.asyncio
async def test_quote_without_board_plan_is_unchanged(noon):
    db = _db({"id": "b1", "meal_plan": "BB"}, [RULE])
    quote = await checkout_benefits.quote_checkout(db, "t", ORDER, {"post_to_folio": True, "booking_id": "b1"})
    assert quote["net"] == 1200 and "all_inclusive" not in quote


@pytest.mark.asyncio
async def test_wristband_required(noon):
    rule = {**RULE, "require_wristband": True}
    db = _db({"id": "b1", "meal_plan": "AI", "all_inclusive_wristband": "W-12"}, [rule])
    with pytest.raises(HTTPException) as exc:
        await checkout_benefits.quote_checkout(db, "t", ORDER, {"post_to_folio": True, "booking_id": "b1"})
    assert exc.value.status_code == 409
    quote = await checkout_benefits.quote_checkout(
        db, "t", ORDER, {"post_to_folio": True, "booking_id": "b1", "wristband_code": "w-12"}
    )
    assert quote["net"] == 960 and quote["all_inclusive"]["wristband_checked"]


@pytest.mark.asyncio
async def test_wristband_rule_survives_commit_requote(noon):
    """The sale transaction re-quotes from the stored quote; it must still
    carry the scanned code, otherwise every wristband room charge got 409."""
    rule = {**RULE, "require_wristband": True}
    booking = {"id": "b1", "meal_plan": "AI", "all_inclusive_wristband": "W-12"}
    db = _db(booking, [rule])
    db.bookings.update_one = AsyncMock()
    quote = await checkout_benefits.quote_checkout(
        db, "t", ORDER, {"post_to_folio": True, "booking_id": "b1", "wristband_code": " w-12 "}
    )
    assert quote["wristband_code"] == "W-12"
    txn = {"id": "txn1", "created_at": "2026-07-01T09:00:00+00:00", "checkout_quote": quote}
    await checkout_benefits.commit_benefits(db, "t", ORDER, txn, session=None)
    db.bookings.update_one.assert_awaited()

    # Wristband reassigned between quote and sale: the sale must refuse.
    db.bookings.find_one = AsyncMock(return_value={**booking, "all_inclusive_wristband": "W-99"})
    with pytest.raises(HTTPException) as exc:
        await checkout_benefits.commit_benefits(db, "t", ORDER, txn, session=None)
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_quote_without_wristband_rule_has_no_code(noon):
    db = _db({"id": "b1", "meal_plan": "AI"}, [RULE])
    quote = await checkout_benefits.quote_checkout(
        db, "t", ORDER, {"post_to_folio": True, "booking_id": "b1", "wristband_code": "W-12"}
    )
    assert "wristband_code" not in quote


def test_folio_lines_zero_for_covered_and_money_for_rest():
    txn = {
        "amount": 960, "tax_amount": 160, "service_charge_amount": 0, "discount_amount": 0,
        "order_items": LINES, "chargeable_items": LINES[1:], "all_inclusive_items": LINES[:1],
    }
    lines = checkout_lines(txn)
    assert sum(line["total"] for line in lines) == 960
    covered = [line for line in lines if line.get("is_all_inclusive")]
    assert len(covered) == 1 and covered[0]["total"] == 0
    assert covered[0]["all_inclusive_original_amount"] == 240


def test_folio_lines_when_everything_is_covered():
    txn = {"amount": 0, "tax_amount": 0, "service_charge_amount": 0, "discount_amount": 0,
           "order_items": LINES[:1], "chargeable_items": [], "all_inclusive_items": LINES[:1]}
    lines = checkout_lines(txn)
    assert len(lines) == 1 and lines[0]["total"] == 0 and lines[0]["is_all_inclusive"]


def _rule_body(**overrides):
    data = {"name": "AI bar", "plan_codes": ["AI"], "categories": ["Drinks"], **overrides}
    return ai.AllInclusiveRule(**data)


def _fake_db(monkeypatch, menu_categories, existing_rule=None):
    fake = SimpleNamespace(
        pos_menu_items=SimpleNamespace(distinct=AsyncMock(return_value=menu_categories)),
        pos_all_inclusive_rules=SimpleNamespace(
            insert_one=AsyncMock(),
            find_one=AsyncMock(return_value=existing_rule),
            update_one=AsyncMock(return_value=SimpleNamespace(matched_count=1)),
        ),
    )
    monkeypatch.setattr(ai, "db", fake)
    return fake


USER = SimpleNamespace(id="u1", tenant_id="t1")


async def test_categories_come_from_menu_and_include_other_for_blank(monkeypatch):
    _fake_db(monkeypatch, ["Drinks", "drinks ", "Food", None, ""])
    res = await ai.list_categories(current_user=USER)
    assert res == {"categories": ["drinks", "food", "other"]}


async def test_create_rejects_category_not_on_menu(monkeypatch):
    fake = _fake_db(monkeypatch, ["Food"])
    with pytest.raises(HTTPException) as err:
        await ai.create_rule(body=_rule_body(categories=["Drinks"]), current_user=USER, _perm=True)
    assert err.value.status_code == 422
    assert "drinks" in err.value.detail
    fake.pos_all_inclusive_rules.insert_one.assert_not_called()


async def test_create_accepts_menu_category_in_any_case(monkeypatch):
    fake = _fake_db(monkeypatch, ["Drinks"])
    doc = await ai.create_rule(body=_rule_body(categories=["DRINKS"]), current_user=USER, _perm=True)
    assert doc["categories"] == ["drinks"]
    fake.pos_all_inclusive_rules.insert_one.assert_awaited_once()


async def test_update_keeps_categories_already_on_the_rule(monkeypatch):
    fake = _fake_db(monkeypatch, ["Food"], existing_rule={"categories": ["drinks"]})
    fake.pos_all_inclusive_rules.find_one = AsyncMock(side_effect=[{"categories": ["drinks"]}, {"id": "r1"}])
    await ai.update_rule(rule_id="r1", body=_rule_body(categories=["drinks", "food"]), current_user=USER, _perm=True)
    fake.pos_all_inclusive_rules.update_one.assert_awaited_once()


async def test_update_rejects_new_unknown_category(monkeypatch):
    fake = _fake_db(monkeypatch, ["Food"], existing_rule={"categories": ["drinks"]})
    with pytest.raises(HTTPException) as err:
        await ai.update_rule(rule_id="r1", body=_rule_body(categories=["snacks"]), current_user=USER, _perm=True)
    assert err.value.status_code == 422
    fake.pos_all_inclusive_rules.update_one.assert_not_called()


async def test_update_missing_rule_is_404(monkeypatch):
    _fake_db(monkeypatch, ["Food"], existing_rule=None)
    with pytest.raises(HTTPException) as err:
        await ai.update_rule(rule_id="nope", body=_rule_body(categories=["food"]), current_user=USER, _perm=True)
    assert err.value.status_code == 404
