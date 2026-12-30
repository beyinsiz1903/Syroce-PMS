"""Yıllık ücretli izin kuralları (4857 sayılı İş Kanunu m.53 ve m.56).

* m.53: işe girişten itibaren en az bir yıl çalışan işçi yıllık izne hak
  kazanır. Hizmet süresi 1–5 yıl (5 dahil) olana 14 gün, 5 yıldan fazla ve
  15 yıldan az olana 20 gün, 15 yıl ve üzeri olana 26 gün verilir. 18 yaş ve
  altı ile 50 yaş ve üstü işçilere 20 günden az izin verilemez.
* m.56: izin süresine rastlayan hafta tatili, ulusal bayram ve genel tatil
  günleri izinden sayılmaz.

Bu modül veritabanına dokunmaz; yalnızca hesap yapar.
"""

from __future__ import annotations

from datetime import date, timedelta

# Haftanın günleri: Pazartesi=0 … Pazar=6. Varsayılan hafta tatili Pazar.
DEFAULT_WEEKLY_REST_DAYS: frozenset[int] = frozenset({6})

# Sabit tarihli ulusal bayram ve genel tatiller (2429 sayılı Kanun).
_FIXED_FULL_DAYS = ((1, 1), (4, 23), (5, 1), (5, 19), (7, 15), (8, 30), (10, 29))
_FIXED_HALF_DAYS = ((10, 28),)

# Dini bayramlar her yıl değişir. Tarihler Diyanet takviminden alınır; listede
# olmayan bir yıl için bayram günleri iş günü sayılır ve sonuç
# ``holiday_calendar_complete=False`` ile işaretlenir.
# yıl: (Ramazan arefe, Ramazan 1. gün, Kurban arefe, Kurban 1. gün)
_RELIGIOUS: dict[int, tuple[date, date, date, date]] = {
    2026: (date(2026, 3, 19), date(2026, 3, 20), date(2026, 5, 26), date(2026, 5, 27)),
    2027: (date(2027, 3, 8), date(2027, 3, 9), date(2027, 5, 15), date(2027, 5, 16)),
}
_RAMAZAN_DAYS = 3
_KURBAN_DAYS = 4


def has_holiday_calendar(year: int) -> bool:
    return year in _RELIGIOUS


def public_holidays(year: int) -> dict[date, float]:
    """Yılın resmi tatilleri: tarih → izinden düşülecek gün (1 tam, 0.5 yarım)."""
    days: dict[date, float] = {}
    for month, day in _FIXED_HALF_DAYS:
        days[date(year, month, day)] = 0.5
    for month, day in _FIXED_FULL_DAYS:
        days[date(year, month, day)] = 1.0
    religious = _RELIGIOUS.get(year)
    if religious:
        ramazan_eve, ramazan_first, kurban_eve, kurban_first = religious
        days.setdefault(ramazan_eve, 0.5)
        days.setdefault(kurban_eve, 0.5)
        for offset in range(_RAMAZAN_DAYS):
            days[ramazan_first + timedelta(days=offset)] = 1.0
        for offset in range(_KURBAN_DAYS):
            days[kurban_first + timedelta(days=offset)] = 1.0
    return days


def _parse_day(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _anniversary(start: date, years: int) -> date:
    try:
        return start.replace(year=start.year + years)
    except ValueError:  # 29 Şubat
        return start.replace(year=start.year + years, day=28)


def weekly_rest_days(staff: dict | None) -> frozenset[int]:
    """Personelin hafta tatili günleri; kayıtta yoksa Pazar."""
    raw = (staff or {}).get("weekly_off_days")
    if isinstance(raw, (list, tuple, set)):
        valid = {int(d) for d in raw if isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6}
        if valid:
            return frozenset(valid)
    return DEFAULT_WEEKLY_REST_DAYS


def statutory_annual_leave_days(hire_date, year: int, birth_date=None) -> int | None:
    """İş Kanunu m.53'e göre ``year`` yılı için kanuni asgari yıllık izin.

    Kıdem, işe giriş yıldönümünün o yıl içindeki gününe göre hesaplanır (hak o
    gün doğar). İşe giriş tarihi bilinmiyorsa ``None`` döner.
    """
    hire = _parse_day(hire_date)
    if hire is None:
        return None
    service_years = year - hire.year
    if service_years < 1:
        return 0
    if service_years <= 5:
        days = 14
    elif service_years < 15:
        days = 20
    else:
        days = 26
    birth = _parse_day(birth_date)
    if birth is not None:
        age_on_anniversary = year - birth.year - (
            (hire.month, hire.day) < (birth.month, birth.day)
        )
        if age_on_anniversary <= 18 or age_on_anniversary >= 50:
            days = max(days, 20)
    return days


def chargeable_leave_days(
    start,
    end,
    *,
    year: int | None = None,
    rest_days: frozenset[int] = DEFAULT_WEEKLY_REST_DAYS,
) -> float:
    """Yıllık izinden düşülecek gün sayısı (m.56).

    Hafta tatili ve resmi tatiller sayılmaz; arefe ve 28 Ekim yarım gündür.
    ``year`` verilirse aralık o yılın içine kırpılır.
    """
    first = _parse_day(start)
    last = _parse_day(end)
    if first is None or last is None:
        return 0
    if year is not None:
        first = max(first, date(year, 1, 1))
        last = min(last, date(year, 12, 31))
    if last < first:
        return 0
    holidays: dict[int, dict[date, float]] = {}
    total = 0.0
    day = first
    while day <= last:
        if day.weekday() not in rest_days:
            off = holidays.setdefault(day.year, public_holidays(day.year)).get(day, 0.0)
            total += 1.0 - off
        day += timedelta(days=1)
    return int(total) if total.is_integer() else total


def holiday_calendar_complete(start, end) -> bool:
    first = _parse_day(start)
    last = _parse_day(end)
    if first is None or last is None:
        return True
    return all(has_holiday_calendar(y) for y in range(first.year, last.year + 1))


def annual_entitlement(balance: dict | None, staff: dict | None, year: int) -> dict:
    """Yılın yıllık izin hakkı ve kaynağı.

    Otelin girdiği değer kanuni asgarinin altındaysa kanuni değer geçerlidir;
    üstündeyse otelin değeri kalır (sözleşmeyle fazlası verilebilir).
    """
    explicit = (balance or {}).get("annual_entitlement")
    staff = staff or {}
    statutory = statutory_annual_leave_days(
        staff.get("hire_date"), year, staff.get("birth_date") or staff.get("date_of_birth")
    )
    if statutory is not None:
        if explicit is not None and explicit >= statutory:
            return {"days": explicit, "statutory": statutory, "source": "configured"}
        if explicit is not None and statutory == 0:
            # Bir yılını doldurmamış personele otel kendi isteğiyle izin tanımlayabilir.
            return {"days": explicit, "statutory": 0, "source": "configured"}
        return {"days": statutory, "statutory": statutory, "source": "statutory"}
    if explicit is not None:
        return {"days": explicit, "statutory": None, "source": "configured"}
    return {"days": 14, "statutory": None, "source": "default_missing_hire_date"}
