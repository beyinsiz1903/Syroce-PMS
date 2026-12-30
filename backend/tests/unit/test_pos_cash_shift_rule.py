"""POS cash is refused without the cashier's open drawer; nothing else is."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from common.result import ServiceResult
from domains.pms import pos_fnb_router_v2 as router
from domains.pms.pos_fnb.cash_shift import CASH_SHIFT_MESSAGE, CASH_SHIFT_REQUIRED, takes_cash


@pytest.mark.parametrize("method, parts, total, to_folio, expected", [
    ("cash", None, 275, False, True),
    (" CASH ", None, 275, False, True),
    ("card", None, 275, False, False),
    ("mixed", [{"method": "card", "amount": 100}, {"method": "cash", "amount": 175}], 275, False, True),
    ("mixed", [{"method": "card", "amount": 100}, {"method": "card", "amount": 175}], 275, False, False),
    # Older clients leave the default method in place when posting to a room.
    ("cash", None, 275, True, False),
    ("cash", None, 0, False, False),
])
def test_only_a_real_cash_payment_needs_a_drawer(method, parts, total, to_folio, expected):
    assert takes_cash(method, parts, total, post_to_folio=to_folio) is expected


async def test_close_endpoint_enforces_the_rule_and_returns_a_code_the_terminal_can_act_on(monkeypatch):
    close = AsyncMock(return_value=ServiceResult.fail(CASH_SHIFT_MESSAGE, CASH_SHIFT_REQUIRED))
    monkeypatch.setattr(router.pos_fnb_service_v2, "close_order", close)
    user = SimpleNamespace(id="u", tenant_id="t", email="", role="waiter")
    with pytest.raises(HTTPException) as exc:
        await router.close_order(router.CloseOrderRequest(order_id="o"), user=user, _perm=None)
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == CASH_SHIFT_REQUIRED
    assert exc.value.detail["message"] == CASH_SHIFT_MESSAGE
    assert close.await_args.kwargs["require_cash_shift"] is True
