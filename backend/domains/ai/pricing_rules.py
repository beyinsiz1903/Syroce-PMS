"""Gelir yönetimi ekranlarının ortak fiyat kuralları (deterministik).

Dinamik Fiyatlandırma ve Talep Tahmini aynı gün ve aynı oda tipi için aynı
fiyatı önermelidir. İki motor kuralları ayrı ayrı tanımladığında ekranlar
birbirini yalanlıyordu; bu yüzden doluluk beklentisi, çarpanlar ve rakip ayarı
yalnızca burada tanımlanır.
"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

HOTEL_TIME_ZONE = ZoneInfo("Europe/Istanbul")
ACTIVE_BOOKING_STATUSES = ["confirmed", "guaranteed", "checked_in"]
# Her oda tipinin 99 kişilik sanal "tutucu" odası doluluk ve ortalama fiyatı bozar.
PHYSICAL_ROOMS = {"is_virtual": {"$ne": True}}

_DEMAND_FACTORS = {"very_high": 1.4, "high": 1.2, "medium": 1.0, "low": 0.9}


def hotel_today() -> date:
    """Otelin takvim günü (sunucu UTC çalışsa bile)."""
    return datetime.now(HOTEL_TIME_ZONE).date()


def parse_day(value: str) -> date:
    """`YYYY-MM-DD` veya ISO zaman damgasının gün kısmı."""
    return date.fromisoformat(str(value)[:10])


def stay_night_query(tenant_id: str, night: date) -> dict:
    """Verilen gece otelde kalacak rezervasyonlar.

    Tarihler hem `YYYY-MM-DD` hem `YYYY-MM-DDTHH:MM` olarak saklanır. Ertesi
    günle karşılaştırmak, saatli kayıtlarda giriş gecesinin atlanmasını ve
    çıkış gününün dolu sayılmasını önler.
    """
    next_day = (night + timedelta(days=1)).isoformat()
    return {
        "tenant_id": tenant_id,
        "check_in": {"$lt": next_day},
        "check_out": {"$gte": next_day},
        "status": {"$in": ACTIVE_BOOKING_STATUSES},
    }


def expected_occupancy(booked: int, total_rooms: int, days_out: int) -> float:
    """Eldeki rezervasyon doluluğu × şeffaf pickup beklentisi (yüzde).

    Gün başına +%1,5, en çok +%60. Eldeki rezervasyon 0 ise beklenti de 0'dır.
    """
    if total_rooms <= 0:
        return 0.0
    pickup = 1.0 + min(max(days_out, 0) * 0.015, 0.6)
    return round(min(100.0, booked / total_rooms * 100 * pickup), 1)


def demand_level(occupancy: float) -> str:
    if occupancy > 85:
        return "very_high"
    if occupancy > 70:
        return "high"
    if occupancy > 50:
        return "medium"
    return "low"


def price_factors(occupancy: float, target: date, today: date) -> dict:
    level = demand_level(occupancy)
    days_until = (target - today).days
    # Yaklaşan tarih zammı yalnızca odalar doluyorsa anlamlıdır: boş otelde son
    # gün fiyatı yükseltmek kalan odaların satılmasını zorlaştırır.
    urgency = 1.0
    if level != "low" and days_until >= 0:
        urgency = 1.3 if days_until <= 3 else 1.1 if days_until <= 7 else 1.0
    return {
        "weekend_factor": 1.3 if target.weekday() >= 4 else 1.0,  # Cuma-Pazar
        "demand_factor": _DEMAND_FACTORS[level],
        "urgency_factor": urgency,
        # Etkinlik faktörü: gerçek etkinlik verisi entegre edilene kadar nötr.
        "event_factor": 1.0,
        "occupancy_forecast": occupancy,
        "demand_level": level,
    }


def describe_rules(factors: dict) -> list[str]:
    """Uygulanan kuralları insan-okur biçimde açıkla."""
    occupancy = factors["occupancy_forecast"]
    prefix = "Düşük doluluk" if factors["demand_factor"] < 1.0 else "Doluluk"
    rules = [f"{prefix} %{occupancy} -> talep çarpanı x{factors['demand_factor']}"]
    if factors["weekend_factor"] > 1.0:
        rules.append(f"Hafta sonu -> x{factors['weekend_factor']}")
    if factors["urgency_factor"] > 1.0:
        rules.append(f"Yaklaşan tarih -> x{factors['urgency_factor']}")
    return rules


def apply_price_rules(base_price: float, factors: dict, competitor_avg: float | None = None) -> tuple[float, list[str]]:
    """Taban fiyata ortak kuralları uygula; (fiyat, açıklamalar) döndür."""
    price = base_price * factors["weekend_factor"] * factors["demand_factor"] * factors["urgency_factor"] * factors["event_factor"]
    rules = describe_rules(factors)
    if competitor_avg is None:
        rules.append("Rakip verisi yok -> rakip ayarı uygulanmadı")
    elif abs(price - competitor_avg) > competitor_avg * 0.3:
        price = (price + competitor_avg) / 2
        rules.append(f"Rakip ortalaması {competitor_avg} -> piyasaya yaklaştırıldı (%30 sapma sınırı)")
    return round(price, 2), rules


def competitor_rates_by_name(docs: list[dict]) -> dict[str, float]:
    rates = {}
    for doc in docs:
        name = doc.get("competitor_name") or doc.get("competitor")
        rate = doc.get("rate")
        if name is not None and rate is not None:
            rates[name] = round(float(rate), 2)
    return rates
