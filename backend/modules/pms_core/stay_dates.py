"""Arrival/departure date checks shared by the group reservation entry points."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import HTTPException


def _day(value: Any, label: str) -> date:
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError as exc:
        raise HTTPException(422, f"{label} tarihi geçersiz; YYYY-AA-GG biçiminde girin") from exc


def ensure_stay_range(check_in: Any, check_out: Any, *, allow_same_day: bool = False) -> None:
    """Refuse a stay whose departure is not after its arrival."""
    arrival, departure = _day(check_in, "Giriş"), _day(check_out, "Çıkış")
    if departure < arrival or (departure == arrival and not allow_same_day):
        raise HTTPException(422, "Çıkış tarihi giriş tarihinden sonra olmalıdır")
