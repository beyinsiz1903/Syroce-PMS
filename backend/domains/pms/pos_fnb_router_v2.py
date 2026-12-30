"""
PMS / POS & F&B — Production Router v2
Routes for enhanced POS operations:
create_order, close_order, void_order, stock_adjust, table_reserve.
"""

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt

from common.context import OperationContext
from common.response import from_service_result
from core.security import get_current_user
from domains.pms.pos_fnb.cash_shift import CASH_SHIFT_MESSAGE, CASH_SHIFT_REQUIRED
from domains.pms.pos_fnb.pos_fnb_service_v2 import pos_fnb_service_v2
from modules.pms_core.role_permission_service import (
    require_module_role,  # v99 DW
    require_op,  # v98 DW
)


def _ok_payload(result):
    """Return service data dict directly so callers see top-level fields
    (e.g. `order_id`, `transaction_id`). Falls back to the envelope only
    when the service returned no data dict."""
    data = result.data
    if isinstance(data, dict):
        return data
    return from_service_result(result)


router = APIRouter(prefix="/api/pos/v2", tags=["POS & F&B v2"])


@router.get("/session")
async def pos_session(user=Depends(get_current_user), _perm=Depends(require_module_role("pos"))):
    ctx = OperationContext.from_user(user)
    return {"tenant_id": ctx.tenant_id, "actor_id": ctx.actor_id}


# ── Schemas ──────────────────────────────────────────────────────────


class OrderItemSchema(BaseModel):
    item_id: str | None = None
    # The server takes name, price and tax from its menu catalog.  They remain
    # optional here only for older clients; none are trusted for calculation.
    name: str | None = None
    quantity: int = Field(default=1, ge=1, le=100)
    price: float | None = Field(default=None, ge=0)
    tax_rate: float | None = Field(default=None, ge=0, le=1)
    station: str = "main"
    special_instructions: str | None = None


class CreateOrderRequest(BaseModel):
    outlet_id: str
    table_number: str | None = None
    items: list[OrderItemSchema]
    guest_name: str | None = None
    booking_id: str | None = None
    order_type: str = "dine_in"
    idempotency_key: str | None = None


class PaymentPart(BaseModel):
    method: str = Field(pattern="^(cash|card)$")
    amount: float = Field(gt=0, allow_inf_nan=False)


class CheckoutOptions(BaseModel):
    folio_id: str | None = Field(default=None, max_length=128)
    quote_id: str = Field(min_length=64, max_length=64)
    coupon_code: str | None = Field(default=None, max_length=64)
    guest_id: str | None = Field(default=None, max_length=128)
    loyalty_points: int = Field(default=0, ge=0)
    currency_code: str | None = Field(default=None, min_length=3, max_length=3)
    wristband_code: str | None = Field(default=None, max_length=64)


class CloseOrderRequest(BaseModel):
    order_id: str
    payment_method: str = "cash"
    post_to_folio: bool = False
    booking_id: str | None = None
    tip_amount: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    idempotency_key: str | None = None
    guest_signature: str | None = None
    payments: list[PaymentPart] | None = None
    checkout_options: CheckoutOptions | None = None
    terminal_id: str | None = Field(default=None, min_length=1, max_length=128)


class CheckoutQuoteRequest(BaseModel):
    folio_id: str | None = Field(default=None, max_length=128)
    order_id: str
    post_to_folio: bool = False
    booking_id: str | None = None
    coupon_code: str | None = Field(default=None, max_length=64)
    guest_id: str | None = None
    loyalty_points: int = Field(default=0, ge=0)
    currency_code: str | None = Field(default=None, min_length=3, max_length=3)
    tip_amount: float = Field(default=0, ge=0, allow_inf_nan=False)
    wristband_code: str | None = Field(default=None, max_length=64)


@router.post("/checkout/quote")
async def checkout_quote(req: CheckoutQuoteRequest, user=Depends(get_current_user), _perm=Depends(require_module_role("pos"))):
    from domains.pms.pos_fnb.checkout_benefits import quote_checkout

    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.get_order(ctx, req.order_id)
    if not result.ok:
        raise HTTPException(404, "Adisyon bulunamadı.")
    order = result.data["order"]
    if order.get("status") not in {"pending", "preparing", "ready"}:
        raise HTTPException(409, "Adisyon açık değil.")
    return await quote_checkout(pos_fnb_service_v2._db, ctx.tenant_id, order, req.model_dump())


class VoidOrderItemRequest(BaseModel):
    line_index: int
    reason: str


class RefundOrderRequest(BaseModel):
    amount: float | None = None
    reason: str
    idempotency_key: str | None = None
    terminal_id: str | None = Field(default=None, min_length=1, max_length=128)


class VoidOrderRequest(BaseModel):
    order_id: str
    reason: str


class AddOrderItemsRequest(BaseModel):
    items: list[OrderItemSchema]
    idempotency_key: str | None = None


class TransferOrderTableRequest(BaseModel):
    to_table_number: str


class MergeOrderTablesRequest(BaseModel):
    target_order_id: str = Field(min_length=1, max_length=100)


class OrderAdjustmentRequest(BaseModel):
    adjustment_type: str = Field(pattern="^(discount|service_charge)$")
    calculation: str = Field(pattern="^(percentage|fixed)$")
    value: float = Field(gt=0)
    reason: str = Field(min_length=3, max_length=500)


class StockAdjustRequest(BaseModel):
    product_id: str
    adjustment_type: str  # in, out, set
    quantity: int
    reason: str
    idempotency_key: str | None = None


class TableReserveRequest(BaseModel):
    outlet_id: str
    table_number: str
    guest_name: str
    reservation_time: str
    party_size: int = 2


class OpenTabRequest(BaseModel):
    outlet_id: str
    table_number: str
    items: list[OrderItemSchema] = []
    guest_name: str | None = None
    guests: int = 1
    idempotency_key: str | None = None


class CloseTabRequest(BaseModel):
    transaction_id: str
    payment_method: str = "cash"


# ── Endpoints ────────────────────────────────────────────────────────


@router.post("/orders")
async def create_order(
    req: CreateOrderRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),  # v99 DW
):
    ctx = OperationContext.from_user(user)
    items_dicts = [item.model_dump() for item in req.items]
    result = await pos_fnb_service_v2.create_order(ctx, req.outlet_id, req.table_number, items_dicts, req.guest_name, req.booking_id, req.order_type, req.idempotency_key)
    if not result.ok:
        status_code = 409 if result.code == "TABLE_UNAVAILABLE" else 400
        raise HTTPException(status_code=status_code, detail=from_service_result(result))
    return _ok_payload(result)


@router.post("/orders/close")
async def close_order(
    req: CloseOrderRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),  # v99 DW
):
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.close_order(
        ctx,
        req.order_id,
        req.payment_method,
        req.post_to_folio,
        req.booking_id,
        req.tip_amount,
        req.idempotency_key,
        req.guest_signature,
        [part.model_dump() for part in req.payments] if req.payments else None,
        checkout_options=req.checkout_options.model_dump() if req.checkout_options else None,
        require_cash_shift=True,
        **({"terminal_id": req.terminal_id} if req.terminal_id else {}),
    )
    if not result.ok:
        if result.code == CASH_SHIFT_REQUIRED:
            # Readable text for every client; the web terminal also acts on the code.
            return JSONResponse({"detail": CASH_SHIFT_MESSAGE, "code": CASH_SHIFT_REQUIRED}, status_code=409)
        # Terminal-state conflicts → 409; everything else → 400.
        status_code = 409 if result.code in {"ORDER_VOIDED", "FOLIO_NOT_OPEN", "BOOKING_NOT_IN_HOUSE"} else 400
        raise HTTPException(status_code=status_code, detail=from_service_result(result))
    return _ok_payload(result)


@router.post("/orders/{order_id}/items/void")
async def void_order_item(
    order_id: str,
    req: VoidOrderItemRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_op("post_charge")),
):
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.void_order_item(ctx, order_id, req.line_index, req.reason)
    if not result.ok:
        status_code = 403 if result.code == "FORBIDDEN" else 409 if result.code == "ORDER_NOT_OPEN" else 400
        raise HTTPException(status_code=status_code, detail=from_service_result(result))
    return _ok_payload(result)


@router.post("/orders/{order_id}/refund")
async def refund_order(
    order_id: str,
    req: RefundOrderRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_op("post_charge")),
):
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.refund_order(ctx, order_id, req.amount, req.reason, req.idempotency_key,
                                                   **({"terminal_id": req.terminal_id} if req.terminal_id else {}))
    if not result.ok:
        status_code = 403 if result.code == "FORBIDDEN" else 409 if result.code in {"ORDER_NOT_CLOSED", "REFUND_LIMIT"} else 400
        raise HTTPException(status_code=status_code, detail=from_service_result(result))
    return _ok_payload(result)


@router.get("/orders/{order_id}")
async def get_order(
    order_id: str,
    user=Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),
):
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.get_order(ctx, order_id)
    if not result.ok:
        raise HTTPException(status_code=404, detail=from_service_result(result))
    return _ok_payload(result)


@router.get('/orders/{order_id}/receipt')
async def get_receipt(order_id: str, user=Depends(get_current_user), _perm=Depends(require_module_role('pos'))):
    from domains.pms.pos_fnb.receipts import receipt_payload
    return await receipt_payload(pos_fnb_service_v2._db, user.tenant_id, order_id)


class PrintReceiptRequest(BaseModel):
    printer_id: str = Field(min_length=1, max_length=128)
    idempotency_key: str = Field(min_length=8, max_length=128)


@router.get('/receipts')
async def recent_receipts(outlet_id: str | None = None, user=Depends(get_current_user), _perm=Depends(require_module_role('pos'))):
    query = {'tenant_id': user.tenant_id, 'status': 'completed'}
    if outlet_id:
        query['outlet_id'] = outlet_id
    rows = await pos_fnb_service_v2._db.pos_transactions.find(query, {'_id': 0, 'order_id': 1, 'order_number': 1,
        'transaction_date': 1, 'total_amount': 1, 'refunded_amount': 1, 'currency': 1, 'checkout_quote.base_currency': 1}).sort('created_at', -1).to_list(30)
    return {'receipts': rows}


@router.post('/orders/{order_id}/receipt/print')
async def print_receipt(order_id: str, req: PrintReceiptRequest, user=Depends(get_current_user), _perm=Depends(require_module_role('pos'))):
    from domains.pms.pos_extensions.pos_print_spool import dispatch_job, enqueue_print_job
    from domains.pms.pos_fnb.receipts import receipt_payload
    database = pos_fnb_service_v2._db
    payload = await receipt_payload(database, user.tenant_id, order_id)
    printer = await database.pos_printers.find_one({'tenant_id': user.tenant_id, 'printer_id': req.printer_id, 'enabled': {'$ne': False}}, {'_id': 0})
    if not printer:
        raise HTTPException(404, 'Etkin yazıcı bulunamadı.')
    from domains.pms.pos_fnb.checkout_benefits import fingerprint
    job, _ = await enqueue_print_job(tenant_id=user.tenant_id, kind='receipt', payload=payload,
        printer_id=req.printer_id, created_by=user.id,
        idempotency_key='receipt:' + fingerprint([order_id, req.printer_id, req.idempotency_key]))
    result = await dispatch_job(job['id'], user)
    success = result.get('status', result.get('job_status')) == 'sent'
    simulated = (result.get('result') or {}).get('driver') == 'simulator'
    return {'success': success, 'job_id': job['id'], 'status': result.get('status', result.get('job_status')),
            'simulated': simulated,
            'message': 'Simülasyon tamamlandı; gerçek baskı yapılmadı.' if success and simulated else
                       'Fiş yazıcıya gönderildi.' if success else 'Baskı başarısız veya belirsiz. Yeniden baskıda kopya çıkabilir; yazıcı kuyruğunu kontrol edin.'}


@router.post("/orders/{order_id}/items")
async def add_order_items(
    order_id: str,
    req: AddOrderItemsRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),
):
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.add_order_items(
        ctx,
        order_id,
        [item.model_dump() for item in req.items],
        req.idempotency_key,
    )
    if not result.ok:
        status_code = 409 if result.code == "ORDER_NOT_OPEN" else 400
        raise HTTPException(status_code=status_code, detail=from_service_result(result))
    return _ok_payload(result)


@router.post("/orders/{order_id}/transfer-table")
async def transfer_order_table(
    order_id: str,
    req: TransferOrderTableRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),
):
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.transfer_order_table(ctx, order_id, req.to_table_number)
    if not result.ok:
        status_code = 409 if result.code in {"ORDER_NOT_OPEN", "TABLE_UNAVAILABLE"} else 400
        raise HTTPException(status_code=status_code, detail=from_service_result(result))
    return _ok_payload(result)


class SplitItemsRequest(BaseModel):
    to_table_number: str = Field(min_length=1, max_length=30)
    quantities: dict[str, StrictInt]
    request_id: str = Field(min_length=16, max_length=100)


@router.post("/orders/{order_id}/split-items")
async def split_order_items(order_id: str, req: SplitItemsRequest, user=Depends(get_current_user),
                            _perm=Depends(require_module_role("pos"))):
    from domains.pms.pos_fnb.item_split import split_items

    result = await split_items(pos_fnb_service_v2._db, user.tenant_id, user.id, order_id,
                               req.to_table_number, req.quantities, req.request_id)
    await pos_fnb_service_v2._broadcast_kitchen_queue(user.tenant_id)
    return result


@router.post("/orders/{order_id}/merge-table")
async def merge_order_tables(
    order_id: str,
    req: MergeOrderTablesRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),
):
    result = await pos_fnb_service_v2.merge_order_tables(OperationContext.from_user(user), order_id, req.target_order_id)
    return _ok_payload(result)


@router.post("/orders/{order_id}/adjustment")
async def adjust_order_total(
    order_id: str,
    req: OrderAdjustmentRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_op("post_charge")),
):
    """Apply a manager-authorized discount or service charge to an open check."""
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.apply_order_adjustment(
        ctx, order_id, req.adjustment_type, req.calculation, req.value, req.reason
    )
    if not result.ok:
        status_code = 403 if result.code == "FORBIDDEN" else 409 if result.code == "ORDER_NOT_OPEN" else 400
        raise HTTPException(status_code=status_code, detail=from_service_result(result))
    return _ok_payload(result)


@router.get("/operations/summary")
async def pos_operations_summary(
    outlet_id: str | None = None,
    user=Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),
):
    """Live manager board: open checks, kitchen SLA and cashier reconciliation."""
    from datetime import UTC, datetime
    from math import isfinite

    from core.database import db

    tenant_id = user.tenant_id
    currency_settings = await db.hotel_settings.find_one({'tenant_id': tenant_id}, {'_id': 0, 'currency': 1}) or {}
    settings = await db.tenant_settings.find_one({"tenant_id": tenant_id}, {"_id": 0, "business_date": 1})
    business_date = str((settings or {}).get("business_date") or datetime.now(UTC).date().isoformat())
    order_query = {"tenant_id": tenant_id, "status": {"$in": ["pending", "preparing", "ready"]}, "payment_status": {"$ne": "paid"}}
    tx_query = {"tenant_id": tenant_id, "transaction_date": business_date, "status": {"$in": ["completed", "refunded"]}}
    kitchen_query = {"tenant_id": tenant_id, "status": {"$in": ["pending", "preparing", "ready"]}}
    if outlet_id:
        order_query["outlet_id"] = outlet_id
        tx_query["outlet_id"] = outlet_id
        kitchen_query["outlet_id"] = outlet_id
    open_orders = await db.pos_orders.find(order_query, {"_id": 0}).sort("created_at", 1).to_list(None)
    transactions = await db.pos_transactions.find(tx_query, {"_id": 0}).to_list(None)
    kitchen = await db.kitchen_orders.find(kitchen_query, {"_id": 0}).sort("ordered_at", 1).to_list(None)
    from domains.pms.pos_fnb.kitchen_refunds import actionable_kitchen_orders

    kitchen = await actionable_kitchen_orders(db, tenant_id, kitchen)
    unverified = 0
    for row in open_orders:
        try:
            valid = row.get('grand_total') is not None and isfinite(float(row['grand_total'])) and float(row['grand_total']) >= 0
        except (TypeError, ValueError):
            valid = False
        if not valid or (row.get('currency') and row['currency'] != currency_settings.get('currency', 'TRY')):
            unverified += 1
    now = datetime.now(UTC)
    overdue_kitchen = 0
    for ticket in kitchen:
        try:
            ordered = datetime.fromisoformat(str(ticket.get("ordered_at", "")).replace("Z", "+00:00"))
            overdue_kitchen += int((now - ordered).total_seconds() > 20 * 60)
        except ValueError:
            continue
    payments: dict[str, float] = {}
    refunds = 0.0
    for transaction in transactions:
        amount = float(transaction.get("total_amount") or transaction.get("amount") or 0)
        if transaction.get("status") == "refunded" or transaction.get("payment_type") == "refund":
            refunds += abs(amount)
        breakdown = transaction.get("payment_breakdown") or [{"method": transaction.get("payment_method") or "unknown", "amount": amount}]
        for part in breakdown:
            method = str(part.get("method") or "unknown")
            payments[method] = round(payments.get(method, 0) + float(part.get("amount") or 0), 2)
    return {
        "business_date": business_date,
        'currency': str(currency_settings.get('currency') or 'TRY').upper(),
        "open_orders": open_orders,
        "open_check_count": len(open_orders),
        "open_check_total": None if unverified else round(sum(float(row['grand_total']) for row in open_orders), 2),
        'pricing_unverified_count': unverified,
        "kitchen_open_count": len(kitchen),
        "kitchen_overdue_count": overdue_kitchen,
        "payment_methods": payments,
        "refund_total": round(refunds, 2),
        'payment_basis': 'İade düşülmüş; oda hesabı nakit/kart tahsilatı değildir.',
        'room_charge_total': round(payments.get('room_charge', 0), 2),
        'net_settled_including_room': round(sum(payments.values()), 2),
        "net_collected": round(sum(value for method, value in payments.items() if method != 'room_charge'), 2),
    }


@router.post("/orders/void")
async def void_order(
    req: VoidOrderRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_op("post_charge")),  # v99 DW
):
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.void_order(ctx, req.order_id, reason=req.reason)
    if not result.ok:
        if result.code == "FORBIDDEN":
            status_code = 403
        elif result.code == "ORDER_CLOSED":
            # Terminal-state conflict — closed orders require refund flow.
            status_code = 409
        else:
            status_code = 400
        raise HTTPException(status_code=status_code, detail=from_service_result(result))
    return _ok_payload(result)


@router.get("/stock/recovery")
async def stock_recovery_list(user=Depends(get_current_user), _perm=Depends(require_op("manage_sales"))):
    rows = await pos_fnb_service_v2._db.pos_orders.find({
        "tenant_id": user.tenant_id, "$or": [
            {"stock_consumption_status": {"$in": ["pending", "failed"]}},
            {"stock_restore_status": {"$in": ["pending", "failed"]}},
        ],
    }, {"_id": 0, "id": 1, "order_number": 1, "created_at": 1,
        "stock_consumption_status": 1, "stock_restore_status": 1,
        "stock_consumption_status_error": 1, "stock_restore_status_error": 1}).sort("created_at", 1).to_list(200)
    return {"jobs": rows}


@router.post("/stock/recovery/{order_id}/retry")
async def retry_stock(order_id: str, user=Depends(get_current_user), _perm=Depends(require_op("manage_sales"))):
    from domains.pms.pos_fnb.stock_recovery import run_stock_job

    ctx = OperationContext.from_user(user)
    db = pos_fnb_service_v2._db
    order = await db.pos_orders.find_one({"tenant_id": ctx.tenant_id, "id": order_id})
    if not order:
        raise HTTPException(404, "Adisyon bulunamadı.")
    for field, restore in (("stock_consumption_status", False), ("stock_restore_status", True)):
        if order.get(field) in {"pending", "failed"}:
            await run_stock_job(db, ctx.tenant_id, order_id, ctx.actor_id, restore=restore)
    return {"success": True, "message": "Stok kayıtları güncellendi."}


@router.post("/stock/adjust")
async def adjust_stock(
    req: StockAdjustRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v98 DW
):
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.adjust_stock(ctx, req.product_id, req.adjustment_type, req.quantity, req.reason, req.idempotency_key)
    if not result.ok:
        raise HTTPException(status_code=400, detail=from_service_result(result))
    return from_service_result(result)


@router.post("/tables/reserve")
async def reserve_table(
    req: TableReserveRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),  # v101 DW
):
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.reserve_table(ctx, req.outlet_id, req.table_number, req.guest_name, req.reservation_time, req.party_size)
    if not result.ok:
        raise HTTPException(status_code=400, detail=from_service_result(result))
    return from_service_result(result)


@router.post("/tabs/open")
async def open_tab(
    req: OpenTabRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),  # v99 DW
):
    ctx = OperationContext.from_user(user)
    items_dicts = [item.model_dump() for item in req.items]
    result = await pos_fnb_service_v2.open_tab(ctx, req.outlet_id, req.table_number, items_dicts, req.guest_name, req.guests, req.idempotency_key)
    if not result.ok:
        # Duplicate open tab on the same table → 409 conflict; else 400.
        status_code = 409 if result.code == "TAB_ALREADY_OPEN" else 400
        raise HTTPException(status_code=status_code, detail=from_service_result(result))
    return _ok_payload(result)


@router.post("/tabs/close")
async def close_tab(
    req: CloseTabRequest,
    user=Depends(get_current_user),
    _perm=Depends(require_module_role("pos")),  # v99 DW
):
    ctx = OperationContext.from_user(user)
    result = await pos_fnb_service_v2.close_tab(ctx, req.transaction_id, req.payment_method)
    if not result.ok:
        status_code = 404 if result.code == "NOT_FOUND" else 400
        raise HTTPException(status_code=status_code, detail=from_service_result(result))
    return _ok_payload(result)
