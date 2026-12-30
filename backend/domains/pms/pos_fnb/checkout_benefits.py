"""Server-priced POS checkout benefits. All redemption writes share the sale session."""
import hashlib
import json
import math
import uuid
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from fastapi import HTTPException

from domains.pms.pos_extensions.pos_coupons import _check_validity, _compute_discount


def money(value):
    try:
        result = Decimal(str(value or 0))
    except (InvalidOperation, ValueError):
        raise HTTPException(422, "Tutar geçersiz.") from None
    if not result.is_finite() or result < 0:
        raise HTTPException(422, "Tutar geçersiz.")
    return float(result.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


async def quote_checkout(db, tenant_id, order, options, session=None):
    """No writes: quote the current order and tenant policies."""
    kw = {"session": session} if session is not None else {}
    settings = await db.hotel_settings.find_one({"tenant_id": tenant_id}, {"_id": 0}, **kw) or {}
    base = str(settings.get("currency") or "TRY").upper()
    gross = money(order.get("grand_total"))
    booking_id = options.get("booking_id") if options.get("post_to_folio") else None
    full_comp = False
    if options.get("post_to_folio"):
        if not booking_id:
            raise HTTPException(422, "Oda hesabı için konaklayan misafiri seçin.")
        booking = await db.bookings.find_one(
            {"tenant_id": tenant_id, "id": booking_id, "status": {"$in": ["checked_in", "in_house"]}},
            {"_id": 0, "id": 1, "is_complimentary": 1, "complimentary_scope": 1, "meal_plan": 1,
             "board_type": 1, "board_code": 1, "rate_plan": 1, "all_inclusive_wristband": 1}, **kw,
        )
        if not booking:
            raise HTTPException(409, "Oda hesabına yalnız giriş yapmış misafirlerin adisyonu aktarılabilir.")
        full_comp = bool(booking.get("is_complimentary") and booking.get("complimentary_scope") == "full")
    all_inclusive, charge_gross = None, gross
    charge_tax = order.get("effective_tax_amount", order.get("tax_amount", 0)) or 0
    if booking_id and not full_comp:
        all_inclusive, charge_gross, charge_tax = await _all_inclusive_part(db, tenant_id, order, booking, options, kw)
    coupon_code = str(options.get("coupon_code") or "").strip().upper()
    guest_id = options.get("guest_id")
    points = int(options.get("loyalty_points") or 0)
    if points < 0:
        raise HTTPException(422, "Puan negatif olamaz.")
    if full_comp and (coupon_code or points or money(options.get("tip_amount"))):
        raise HTTPException(422, "Tam ikramlı oda aktarımında kupon, puan veya bahşiş kullanılamaz.")
    if options.get("post_to_folio") and money(options.get("tip_amount")):
        # Folio allocation represents sales and service charges, not a tip
        # liability. Do not confirm more room debt than the source can post.
        raise HTTPException(422, "Bahşişli adisyon oda hesabına aktarılamaz. Bahşişi kaldırın veya nakit/kart ödeme seçin.")
    coupon, coupon_discount = None, 0.0
    if coupon_code:
        coupon = await db.pos_coupons.find_one({"tenant_id": tenant_id, "code": coupon_code}, {"_id": 0}, **kw)
        if not coupon:
            raise HTTPException(409, "Kupon bulunamadı.")
        valid, reason = _check_validity(coupon, charge_gross, datetime.now(UTC))
        if not valid:
            raise HTTPException(409, reason)
        coupon_discount = money(_compute_discount(coupon, charge_gross))
    loyalty_discount, earned = 0.0, 0
    policy = {}
    if guest_id:
        guest = await db.guests.find_one({"tenant_id": tenant_id, "id": guest_id}, {"id": 1}, **kw)
        if not guest:
            raise HTTPException(404, "Misafir bu tesiste bulunamadı.")
        policy = await db.loyalty_pos_settings.find_one({"tenant_id": tenant_id}, {"_id": 0}, **kw) or {
            "active": True, "earn_points_per_unit": 1, "redeem_value_per_point": .1, "min_redeem_points": 10,
        }
        if not policy.get("active", True):
            raise HTTPException(409, "Sadakat programı etkin değil.")
        if points:
            if points < int(policy.get("min_redeem_points", 10)):
                raise HTTPException(409, "Asgari puan kullanımına ulaşılmadı.")
            account = await db.loyalty_pos_accounts.find_one({"tenant_id": tenant_id, "guest_id": guest_id}, {"_id": 0}, **kw) or {}
            if points > int(account.get("balance", 0)):
                raise HTTPException(409, "Puan bakiyesi yetersiz.")
            loyalty_discount = money(Decimal(points) * Decimal(str(policy.get("redeem_value_per_point", .1))))
    elif points:
        raise HTTPException(422, "Puan kullanımı için misafir seçin.")
    if loyalty_discount > money(charge_gross - coupon_discount):
        raise HTTPException(409, "Puan indirimi kalan adisyon tutarını aşamaz.")
    net = money(charge_gross - coupon_discount - loyalty_discount)
    complimentary_discount = net if full_comp else 0.0
    if full_comp:
        net = 0.0
    tip = money(options.get("tip_amount"))
    if guest_id:
        rate = Decimal(str(policy.get("earn_points_per_unit", 1)))
        if not rate.is_finite() or rate < 0:
            raise HTTPException(409, "Sadakat kazanım oranı geçersiz.")
        earned = math.floor(Decimal(str(net)) * rate)
    code = str(options.get("currency_code") or base).upper()
    rate_doc, rate = None, 1.0
    if code != base:
        rate_doc = await db.pos_exchange_rates.find_one(
            {"tenant_id": tenant_id, "currency_code": code, "base_currency": base},
            {"_id": 0}, sort=[("valid_at", -1)], **kw,
        )
        if not rate_doc:
            raise HTTPException(409, "Bu döviz için geçerli kur tanımlanmamış.")
        rate = float(rate_doc["rate_to_base"])
        if not math.isfinite(rate) or rate <= 0:
            raise HTTPException(409, "Döviz kuru geçersiz.")
    payable = money(net + tip)
    quote = {
        "order_id": order["id"], "base_currency": base, "currency_code": code,
        "gross": gross, "coupon_code": coupon_code or None, "coupon_discount": coupon_discount,
        "guest_id": guest_id, "loyalty_points": points, "loyalty_discount": loyalty_discount,
        "points_earned": earned, "net": net, "tip_amount": tip, "payable": payable,
        "rate_used": rate, "rate_id": (rate_doc or {}).get("id"),
        "amount_foreign": money(Decimal(str(payable)) / Decimal(str(rate))),
        "tax_amount": money(Decimal(str(charge_tax)) * Decimal(str(net)) / Decimal(str(charge_gross))) if charge_gross else 0,
    }
    if all_inclusive:
        quote["all_inclusive"] = all_inclusive
        if all_inclusive.get("wristband_checked"):
            # commit_benefits re-quotes from this stored quote inside the sale
            # transaction; without the scanned code that re-quote refused the
            # wristband rule and the room charge could never close.
            quote["wristband_code"] = str(options.get("wristband_code") or "").strip().upper()
    if booking_id and options.get("folio_id"):
        target = await db.folios.find_one({"tenant_id": tenant_id, "id": options["folio_id"],
            "booking_id": booking_id, "status": "open", "folio_type": {"$in": ["guest", None]}},
            {"_id": 0, "id": 1, "currency": 1}, **kw)
        if not target or target.get("currency") != base:
            raise HTTPException(409, "Seçilen oyuncu folyosu kapalı veya para birimi uyumsuz")
        quote["folio_id"] = target["id"]
    if booking_id:
        quote.update(post_to_folio=True, booking_id=booking_id,
                     is_complimentary=full_comp, complimentary_discount=complimentary_discount)
    # Explicit residual: never hide foreign minor-unit rounding in sales/tax.
    quote["fx_rounding_base"] = float(
        (Decimal(str(quote["amount_foreign"])) * Decimal(str(rate)) - Decimal(str(payable)))
        .quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    )
    quote["quote_id"] = fingerprint({
        "quote": quote, "lines": order.get("order_items"), "adjustments": order.get("adjustments"),
        "coupon": coupon, "policy": policy,
    })
    return quote


async def _all_inclusive_part(db, tenant_id, order, booking, options, kw):
    """Split the check into lines the board plan covers and lines it does not."""
    from domains.pms.pos_extensions.pos_all_inclusive import applicable_rules, split_lines, wristband_matches
    from domains.pms.pos_extensions.pos_happy_hour import hotel_local_time

    from .order_pricing import reprice_order

    gross = money(order.get("grand_total"))
    tax = order.get("effective_tax_amount", order.get("tax_amount", 0)) or 0
    collection = getattr(db, "pos_all_inclusive_rules", None)
    if collection is None:
        return None, gross, tax
    rules = await collection.find({"tenant_id": tenant_id, "active": {"$ne": False}}, {"_id": 0}, **kw).to_list(200)
    if not rules:
        return None, gross, tax
    local_now = await hotel_local_time(db, tenant_id, datetime.now(UTC))
    matching = applicable_rules(rules, booking, order.get("outlet_id"), local_now)
    included, chargeable, used = split_lines(matching, order.get("order_items") or [])
    if not included:
        return None, gross, tax
    needs_wristband = any(rule.get("require_wristband") for rule in used)
    if needs_wristband and not wristband_matches(booking, options.get("wristband_code")):
        raise HTTPException(409, "Her şey dahil için misafirin bileklik kodunu okutun veya girin.")
    priced = reprice_order(order, items=chargeable)
    charge_gross = money(priced["grand_total"])
    info = {
        "rule_ids": [rule["id"] for rule in used],
        "rule_name": ", ".join(str(rule.get("name") or "") for rule in used),
        "plan_codes": sorted({code for rule in used for code in rule.get("plan_codes") or []}),
        "included_line_ids": [line.get("line_id") for line in included],
        "included_amount": money(Decimal(str(gross)) - Decimal(str(charge_gross))),
        "chargeable_discount_amount": priced["discount_amount"],
        "chargeable_service_charge_amount": priced["service_charge_amount"],
        "wristband_checked": needs_wristband,
    }
    return info, charge_gross, priced["effective_tax_amount"]


async def commit_benefits(db, tenant_id, order, txn, session):
    quote = txn.get("checkout_quote")
    if not quote:
        return
    fresh = await quote_checkout(db, tenant_id, order, quote, session=session)
    if fresh["quote_id"] != quote["quote_id"]:
        raise HTTPException(409, "Fiyat, kur veya avantajlar değişti. Ödeme özetini yeniden onaylayın.")
    if quote.get("folio_id"):
        guard = await db.folios.update_one({"tenant_id": tenant_id, "id": quote["folio_id"],
            "booking_id": quote["booking_id"], "status": "open"}, {"$inc": {"pos_checkout_revision": 1}}, session=session)
        if guard.matched_count != 1:
            raise HTTPException(409, "Seçilen folyo değişti; ödeme özetini yenileyin.")
    if quote.get("post_to_folio"):
        # Touch the booking inside the sale transaction, so a concurrent
        # checkout/comp edit conflicts instead of committing a stale policy.
        await db.bookings.update_one(
            {"tenant_id": tenant_id, "id": quote["booking_id"]},
            {"$inc": {"pos_checkout_revision": 1}}, session=session,
        )
    if quote["coupon_code"]:
        changed = await db.pos_coupons.update_one(
            {"tenant_id": tenant_id, "code": quote["coupon_code"], "active": {"$ne": False},
             "$expr": {"$lt": [{"$ifNull": ["$used_count", 0]}, {"$ifNull": ["$max_uses", 1]}]}},
            {"$inc": {"used_count": 1}}, session=session,
        )
        if changed.modified_count != 1:
            raise HTTPException(409, "Kupon kullanım limiti doldu.")
        await db.pos_coupon_redemptions.insert_one({
            "id": str(uuid.uuid4()), "tenant_id": tenant_id, "order_id": order["id"],
            "transaction_id": txn["id"], "code": quote["coupon_code"],
            "discount_amount": quote["coupon_discount"], "created_at": txn["created_at"],
            "idempotency_key": "checkout:" + order["id"],
        }, session=session)
    guest_id = quote["guest_id"]
    if guest_id:
        used, earned = quote["loyalty_points"], quote["points_earned"]
        query = {"tenant_id": tenant_id, "guest_id": guest_id}
        if used:
            query["balance"] = {"$gte": used}
        changed = await db.loyalty_pos_accounts.update_one(query, {
            "$inc": {"balance": earned - used, "lifetime_earned": earned, "lifetime_redeemed": used},
            "$set": {"updated_at": txn["created_at"]},
        }, upsert=not used, session=session)
        if used and changed.matched_count != 1:
            raise HTTPException(409, "Puan bakiyesi başka işlemde değişti.")
        await db.loyalty_pos_ledger.insert_one({
            "id": str(uuid.uuid4()), "tenant_id": tenant_id, "guest_id": guest_id,
            "order_id": order["id"], "transaction_id": txn["id"], "kind": "checkout",
            "points": earned - used, "points_earned": earned, "points_redeemed": used,
            "discount_value": quote["loyalty_discount"], "created_at": txn["created_at"],
            "idempotency_key": "checkout:" + order["id"],
        }, session=session)


async def reverse_benefits(db, tenant_id, sale, refund, paid, cumulative, session):
    """Reverse points cumulatively, including rounding residue on full refund.

    A previously spent reward may leave a negative balance (debt); it must not
    block a monetary refund. Coupon usage remains consumed to prevent reuse.
    """
    quote = sale.get("checkout_quote") or {}
    guest_id = quote.get("guest_id")
    if not guest_id or not paid:
        return
    earned, redeemed = quote["points_earned"], quote["loyalty_points"]
    ratio = min(Decimal(1), Decimal(str(cumulative)) / Decimal(str(paid)))
    earn_target, redeem_target = int(Decimal(earned) * ratio), int(Decimal(redeemed) * ratio)
    earn_delta = earn_target - int(sale.get("loyalty_earned_reversed", 0))
    redeem_delta = redeem_target - int(sale.get("loyalty_redeemed_restored", 0))
    await db.loyalty_pos_accounts.update_one(
        {"tenant_id": tenant_id, "guest_id": guest_id},
        {"$inc": {"balance": redeem_delta - earn_delta, "lifetime_earned": -earn_delta,
                  "lifetime_redeemed": -redeem_delta}}, session=session,
    )
    await db.pos_transactions.update_one(
        {"tenant_id": tenant_id, "id": sale["id"]},
        {"$set": {"loyalty_earned_reversed": earn_target, "loyalty_redeemed_restored": redeem_target}},
        session=session,
    )
    await db.loyalty_pos_ledger.insert_one({
        "id": str(uuid.uuid4()), "tenant_id": tenant_id, "guest_id": guest_id,
        "order_id": sale["order_id"], "transaction_id": refund["id"], "kind": "refund",
        "points": redeem_delta - earn_delta, "created_at": refund["created_at"],
    }, session=session)
