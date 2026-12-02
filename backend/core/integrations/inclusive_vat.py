"""VAT-inclusive price lines rounded in the source currency."""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from fastapi import HTTPException


def bounded_decimal(value, maximum):
    try:
        number = Decimal(str(value))
        if not number.is_finite() or not 0 <= number <= maximum or number != number.quantize(Decimal(".01")):
            raise ValueError
        return number
    except (ValueError, TypeError, InvalidOperation):
        raise HTTPException(422, "Tutar veya KDV oranı geçersiz. En fazla iki ondalık hane kullanın.") from None


def inclusive_line(kind, gross, rate):
    gross = bounded_decimal(gross, 10**9)
    rate = bounded_decimal(rate, 100)
    net = (gross / (1 + rate / 100)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    return {"department": kind, "gross": float(gross), "net": float(net),
            "vat": float(gross - net), "vat_rate": str(rate)}
