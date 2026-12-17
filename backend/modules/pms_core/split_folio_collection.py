"""Record a received split tender as one folio and cashier operation."""
import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from uuid import uuid4
from weakref import WeakValueDictionary

from fastapi import HTTPException
from pydantic import AliasChoices, BaseModel, Field
from pymongo.errors import DuplicateKeyError

from core.booking_atomicity import is_replica_set_unavailable, with_resource_locks
from core.booking_payment_state import refresh_booking_payment_state
from core.business_date_service import stamp_open_business_date
from core.report_cache import invalidate_financial_report_caches, invalidate_receivable_report_caches
from domains.pms.cashier_service import get_active_shift, record_cash_transaction
from modules.pms_core.enterprise_billing import manual_collection_method, require_cent_currency
from modules.pms_core.folio_selection import select_booking_folio
from modules.pms_core.payment_cashier_snapshot import cashier_values
from modules.pms_core.receivable_reporting import folio_snapshots
from modules.pms_core.report_money import currency_code
from shared_kernel.idempotency import build_request_hash

MAX_TENDERS = 8
_shift_writers = WeakValueDictionary()


class SplitTender(BaseModel):
    method: str = Field(validation_alias=AliasChoices("method", "payment_method"), max_length=32)
    amount: Decimal = Field(gt=0, le=1_000_000_000, decimal_places=2, max_digits=12)
    reference: str | None = Field(default=None, max_length=200)
    received_to_try_rate: float | None = Field(default=None, gt=0, le=1_000_000_000)


class SplitCollection(BaseModel):
    payments: list[SplitTender] = Field(min_length=2, max_length=MAX_TENDERS)
    currency: str | None = Field(default=None, min_length=3, max_length=3)


def _normalize_method(method):
    method = manual_collection_method(method)
    return {"credit_card": "card", "transfer": "bank_transfer"}.get(method, method)


async def collect_split_folio(database, actor, booking_id, data, *, folio_id, request_key, full_balance=False):
    tenant_id = actor.tenant_id
    tenders = [line.model_copy(update={
        "method": _normalize_method(line.method),
        "reference": (line.reference or "").strip() or None,
    }) for line in data.payments]
    methods = [line.method for line in tenders]
    if len(set(methods)) < 2:
        raise HTTPException(422, "Karma tahsilat için en az iki farklı ödeme yöntemi seçin.")
    total = sum(line.amount for line in tenders)
    operation_id = sha256(f"{tenant_id}|{booking_id}|{request_key}".encode()).hexdigest()
    intent = build_request_hash({
        "folio_id": folio_id, "currency": data.currency, "full_balance": full_balance,
        "payments": [line.model_dump(mode="json") for line in tenders],
    })

    async def post(session):
        kw = {"session": session}
        previous = await database.folio_split_collections.find_one({"_id": operation_id, "tenant_id": tenant_id}, **kw)
        if previous:
            if previous["intent"] != intent:
                raise HTTPException(409, "Aynı tahsilat anahtarı farklı bir ödeme için kullanılamaz.")
            return {**previous["response"], "replayed": True}

        booking_query = {"id": booking_id, "tenant_id": tenant_id}
        booking = await database.bookings.find_one(booking_query, {"_id": 0}, **kw)
        if not booking:
            raise HTTPException(404, "Rezervasyon bulunamadı.")
        if booking.get("folio_merged_to") or booking.get("status") in {"cancelled", "no_show"}:
            raise HTTPException(409, "Tahsilat için etkin rezervasyonun açık folyosunu seçin.")
        folio = await select_booking_folio(database, tenant_id, booking_id, folio_id, session=session)
        if not folio:
            raise HTTPException(409, "Karma tahsilat için açık folyo gerekli.")
        currency = require_cent_currency(folio.get("currency") or booking.get("currency"))
        if data.currency and require_cent_currency(data.currency) != currency:
            raise HTTPException(422, "Tahsilat para birimi seçilen folyoyla eşleşmeli.")
        snapshot = (await folio_snapshots(database, tenant_id, [folio], fallback_currency=currency,
            include_booking_extras=True, session=session))[folio["id"]]
        balances = snapshot["balance_by_currency"]
        if any(code != currency and value for code, value in balances.items()):
            raise HTTPException(409, "Birden fazla para birimi içeren folyoyu önce uzlaştırın.")
        balance = Decimal(str(balances.get(currency, 0)))
        if total > balance or (full_balance and total != balance):
            raise HTTPException(409, "Tahsilat tutarlarını açık folyo bakiyesiyle karşılaştırıp yeniden deneyin.")

        day = {}
        await stamp_open_business_date(database, tenant_id, day)
        shift = await get_active_shift(tenant_id, session=session)
        if not shift or str(shift.get("business_date") or "")[:10] != day["business_date"]:
            raise HTTPException(409, "Karma tahsilat için güncel iş gününe ait açık kasa vardiyası gerekli.")

        now = datetime.now(UTC).isoformat()
        payments = []
        for index, line in enumerate(tenders):
            amount = float(line.amount)
            payment = {
                "id": str(uuid4()), "tenant_id": tenant_id, "booking_id": booking_id, "folio_id": folio["id"],
                "amount": amount, "method": line.method, "currency": currency, "received_currency": currency,
                "received_amount": amount, "exchange_rate": 1, "received_to_try_rate": line.received_to_try_rate,
                "payment_type": "final" if total == balance and index == len(tenders) - 1 else "interim",
                "reference": line.reference, "status": "paid", "voided": False,
                "processed_at": now, "processed_by": actor.id, "processed_by_name": actor.name,
                "split_collection_id": operation_id, **day,
            }
            cash = cashier_values(payment)
            await database.payments.insert_one({**payment}, **kw)
            txn = await record_cash_transaction(tenant_id=tenant_id, **cash, method=line.method, direction="in",
                description=f"Karma tahsilat · {folio.get('folio_number') or folio['id']}",
                txn_type="folio_payment", ref_type="payment", ref_id=payment["id"],
                created_by=actor.email, created_by_name=actor.name, session=session, require_open_shift=True,
                idempotency_key=f"payment:{payment['id']}")
            if not txn or txn.get("business_date") != day["business_date"]:
                raise HTTPException(409, "Kasa vardiyası değişti. Tahsilatı yeniden deneyin.")
            payments.append(payment)

        remaining = float(balance - total)
        await database.folios.update_one(
            {"id": folio["id"], "booking_id": booking_id, "tenant_id": tenant_id},
            {"$set": {"balance": remaining, "balance_by_currency": {currency: remaining}}}, **kw,
        )
        if currency_code(booking.get("currency"), currency) == currency:
            await database.bookings.update_one(booking_query,
                [{"$set": {"paid_amount": {"$add": [{"$ifNull": ["$paid_amount", 0]}, float(total)]}}}], **kw)
        await refresh_booking_payment_state(database, tenant_id, booking_id, session=session, strict=True)
        await database.reservation_activity_log.insert_one({
            "id": str(uuid4()), "tenant_id": tenant_id, "booking_id": booking_id,
            "action": "payment_recorded", "actor": actor.name, "created_at": now,
            "details": {"folio_id": folio["id"], "amount": float(total), "currency": currency,
                "methods": methods, "split_collection_id": operation_id, "payment_ids": [row["id"] for row in payments]},
        }, **kw)
        response = {"success": True, "booking_id": booking_id, "folio_id": folio["id"], "currency": currency,
            "payments_processed": len(payments), "total_amount": float(total), "payment_methods": methods,
            "balance": remaining, "payment_ids": [row["id"] for row in payments]}
        await database.folio_split_collections.insert_one(
            {"_id": operation_id, "tenant_id": tenant_id, "intent": intent, "response": response}, **kw,
        )
        return response

    try:
        # Every receipt writes the same open shift document for this property.
        # Queue callers sharing this API process to avoid a retry storm. The
        # MongoDB transaction still arbitrates against other processes and
        # other cashier workflows, including a simultaneous shift close.
        slot = (asyncio.get_running_loop(), tenant_id)
        shift_writer = _shift_writers.setdefault(slot, asyncio.Lock())
        async with shift_writer:
            result = await with_resource_locks(client=database.client, db=database, tenant_id=tenant_id,
                locks_collection="reservation_financial_locks", resources=[("booking", booking_id)], callback=post)
    except DuplicateKeyError as exc:
        raise HTTPException(409, "Tahsilat referansı veya işlem kaydı zaten kullanılmış. Folyo hareketlerini kontrol edin.") from exc
    except Exception as exc:
        if is_replica_set_unavailable(exc):
            raise HTTPException(503, "Karma tahsilat için atomik kayıt desteği gerekli.") from exc
        raise

    invalidate_financial_report_caches(tenant_id)
    invalidate_receivable_report_caches(tenant_id)
    return result
