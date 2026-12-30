"""
Rule-Based Pricing Engine (Kural Bazlı Fiyatlandırma)
Deterministik fiyat önerisi: gerçek doluluk + hafta sonu + aciliyet kuralları.
Rakip fiyatları yalnızca gerçek competitor_rates koleksiyonundan okunur.
Rastgele (random) değer kullanılmaz; aynı girdi her zaman aynı çıktıyı verir.
"""

from domains.ai.pricing_rules import (
    PHYSICAL_ROOMS,
    apply_price_rules,
    competitor_rates_by_name,
    expected_occupancy,
    hotel_today,
    parse_day,
    price_factors,
    stay_night_query,
)


class DynamicPricingEngine:
    """Kural bazlı (deterministik) fiyatlandırma motoru"""

    def __init__(self, db):
        self.db = db

    async def _resolve_base_price(self, tenant_id: str, room_type: str | None = None) -> float | None:
        """Taban fiyatı GERÇEK oda kayıtlarından türet (uydurma sabit yok).

        Önce verilen oda tipinin yapılandırılmış base_price ortalaması; yoksa
        çağıran mülk geneline düşebilir. Hiç gerçek fiyat yoksa None döner
        (fail-closed) — asla sabit bir sayı uydurulmaz.
        """
        query: dict = {"tenant_id": tenant_id, "base_price": {"$gt": 0}, **PHYSICAL_ROOMS}
        if room_type:
            query["room_type"] = room_type
        prices = []
        rows = await self.db.rooms.find(query, {"_id": 0, "base_price": 1}).to_list(5000)
        for r in rows:
            bp = r.get("base_price")
            try:
                bp = float(bp)
            except (TypeError, ValueError):
                continue
            if bp > 0:
                prices.append(bp)
        if not prices:
            return None
        return round(sum(prices) / len(prices), 2)

    async def get_competitor_rates(self, tenant_id: str, date: str, room_type: str | None) -> dict:
        """Rakip otel fiyatlarını yalnızca gerçek competitor_rates koleksiyonundan getir.

        Kayıt yoksa available=False döner; uydurma/rastgele rakip fiyatı üretilmez.
        """
        docs = []
        if room_type:
            docs = await self.db.competitor_rates.find(
                {
                    "tenant_id": tenant_id,
                    "date": date,
                    "room_type": room_type,
                },
                {"_id": 0},
            ).to_list(50)

        competitors = competitor_rates_by_name(docs)
        if not competitors:
            return {
                "available": False,
                "competitors": {},
                "average": None,
                "min": None,
                "max": None,
            }

        values = list(competitors.values())
        avg_competitor = sum(values) / len(values)
        return {
            "available": True,
            "competitors": competitors,
            "average": round(avg_competitor, 2),
            "min": round(min(values), 2),
            "max": round(max(values), 2),
        }

    async def calculate_demand_factors(self, tenant_id: str, target_date: str) -> dict:
        """Talep faktörlerini gerçek girdilerden deterministik hesapla."""
        target = parse_day(target_date)
        today = hotel_today()
        total_rooms = await self.db.rooms.count_documents({"tenant_id": tenant_id, **PHYSICAL_ROOMS})
        booked = await self.db.bookings.count_documents(stay_night_query(tenant_id, target))
        occupancy = expected_occupancy(booked, total_rooms, (target - today).days)
        return price_factors(occupancy, target, today)

    async def recommend_price(self, tenant_id: str, room_type: str | None, target_date: str) -> dict:
        """Kural bazlı (deterministik) fiyat önerisi.

        Oda tipi verilmezse otelin ortalama taban fiyatı kullanılır; Talep
        Tahmini tablosunun "Tüm oda tipleri" görünümüyle aynı temeldir.
        """
        # Rakip verisi (yalnızca gerçek kayıtlardan)
        comp_data = await self.get_competitor_rates(tenant_id, target_date, room_type)

        # Talep faktörleri
        demand = await self.calculate_demand_factors(tenant_id, target_date)

        # Taban fiyat GERÇEK oda kayıtlarından — uydurma sabit yok.
        base_price = await self._resolve_base_price(tenant_id, room_type)
        base_note = None
        if base_price is None and room_type:
            # Oda tipi için fiyat yok -> mülk geneli gerçek ortalamaya düş.
            base_price = await self._resolve_base_price(tenant_id, None)
            if base_price is not None:
                base_note = f"Oda tipi '{room_type}' için taban fiyat yok -> otel geneli ortalama ({base_price}) kullanıldı"
        if base_price is None:
            # Hic gercek taban fiyat yok -> fail-closed (oneri uretilemez).
            return {
                "room_type": room_type,
                "target_date": target_date,
                "recommended_price": None,
                "min_price": None,
                "max_price": None,
                "pricing_method": "base_price_unavailable",
                "applied_rules": ["Oda taban fiyatı girilmemiş -> fiyat önerisi üretilemedi. Oda taban fiyatlarını oda kayıtlarından girin."],
                "competitor_data": comp_data,
                "demand_factors": demand,
                "demand_level": demand["demand_level"],
                "current_price": None,
                "price_change_pct": None,
                "data_available": False,
            }

        competitor_avg = comp_data["average"] if comp_data.get("available") else None
        recommended, applied_rules = apply_price_rules(base_price, demand, competitor_avg)
        if base_note:
            applied_rules.insert(0, base_note)

        min_price = recommended * 0.85
        max_price = recommended * 1.25

        return {
            "room_type": room_type,
            "target_date": target_date,
            "recommended_price": recommended,
            "min_price": round(min_price, 2),
            "max_price": round(max_price, 2),
            "pricing_method": "rule_based_deterministic",
            "applied_rules": applied_rules,
            "competitor_data": comp_data,
            "demand_factors": demand,
            "demand_level": demand["demand_level"],
            "current_price": base_price,
            "price_change_pct": round(((recommended - base_price) / base_price) * 100, 2),
            "data_available": True,
        }


# Global instance
pricing_engine = None


def get_pricing_engine(db):
    global pricing_engine
    if pricing_engine is None:
        pricing_engine = DynamicPricingEngine(db)
    return pricing_engine
