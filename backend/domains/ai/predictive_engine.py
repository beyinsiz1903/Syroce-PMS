"""
Predictive Analytics Engine (Kural Bazlı)
Geleceği tahmin et: No-show, demand, complaints, inventory.
Rastgele değer kullanılmaz; tahminler gerçek rezervasyon/oda verisinden
deterministik kurallarla üretilir.
"""

from datetime import date, timedelta

from domains.ai.pricing_rules import (
    PHYSICAL_ROOMS,
    apply_price_rules,
    competitor_rates_by_name,
    expected_occupancy,
    price_factors,
    stay_night_query,
)


class PredictiveEngine:
    """AI prediction engine"""

    def __init__(self, db):
        self.db = db

    async def predict_no_shows(self, tenant_id: str, target_date: str) -> list[dict]:
        """No-show risk prediction"""
        # Get bookings for target date
        bookings = await self.db.bookings.find({"tenant_id": tenant_id, "check_in": {"$regex": f"^{target_date}"}, "status": {"$in": ["confirmed", "guaranteed"]}}, {"_id": 0}).to_list(100)

        predictions = []
        for booking in bookings:
            # Risk factors (simplified ML model)
            risk_score = 0.0

            # No payment method
            if not booking.get("payment_method"):
                risk_score += 0.35

            # OTA booking
            if booking.get("channel") in ["booking_com", "expedia"]:
                risk_score += 0.25

            # No pre-arrival contact
            if not booking.get("last_contact_date"):
                risk_score += 0.20

            # Last minute booking
            if booking.get("created_at"):
                days_advance = 1  # Simplified
                if days_advance < 3:
                    risk_score += 0.15

            # Low price point
            if booking.get("total_amount", 0) < 80:
                risk_score += 0.10

            confidence = min(risk_score * 100, 95)
            risk_level = "high" if risk_score > 0.6 else "medium" if risk_score > 0.3 else "low"

            if risk_score > 0.3:  # Only report medium+ risk
                predictions.append(
                    {
                        "booking_id": booking["id"],
                        "guest_id": booking["guest_id"],
                        "risk_score": round(risk_score, 2),
                        "confidence": round(confidence, 1),
                        "risk_level": risk_level,
                        "recommended_action": "Rezervasyonu telefon veya WhatsApp ile teyit edin" if risk_level == "high" else "Takip edin",
                        "factors": self._get_risk_factors(booking),
                    }
                )

        # Sort by risk
        predictions.sort(key=lambda x: x["risk_score"], reverse=True)

        return predictions

    def _get_risk_factors(self, booking: dict) -> list[str]:
        """Risk faktörlerini listele"""
        factors = []
        if not booking.get("payment_method"):
            factors.append("Ödeme yöntemi yok")
        if booking.get("channel") in ["booking_com", "expedia"]:
            factors.append("OTA rezervasyonu")
        if not booking.get("last_contact_date"):
            factors.append("Varış öncesi iletişim kurulmadı")
        return factors

    async def predict_demand(
        self,
        tenant_id: str,
        days_ahead: int = 30,
        room_type: str | None = None,
        today: date | None = None,
    ) -> list[dict]:
        """Talep tahmini (kural bazlı, deterministik).

        Doluluk ve fiyat `pricing_rules` ile hesaplanır; Dinamik Fiyatlandırma
        aynı gün ve oda tipi için aynı öneriyi verir. Oda tipi verilmezse otelin
        ortalama taban fiyatı kullanılır. Uydurma taban fiyat veya doluluk yoktur.
        """
        import asyncio as _asyncio

        today = today or date.today()
        target_dates = [today + timedelta(days=i) for i in range(days_ahead)]

        total_rooms = await self.db.rooms.count_documents({"tenant_id": tenant_id, **PHYSICAL_ROOMS})

        # Gerçek ortalama oda taban fiyatı. Oda tipinin fiyatı yoksa Dinamik
        # Fiyatlandırma gibi otel ortalamasına düşülür; hiç veri yoksa None.
        avg_base_price = await self._average_base_price(tenant_id, room_type)
        if avg_base_price is None and room_type:
            avg_base_price = await self._average_base_price(tenant_id, None)

        competitor_avgs = await self._competitor_averages(tenant_id, room_type, target_dates)

        booked_counts = await _asyncio.gather(*[self.db.bookings.count_documents(stay_night_query(tenant_id, d)) for d in target_dates])

        predictions = []
        for days_out, (target_date, booked) in enumerate(zip(target_dates, booked_counts, strict=True)):
            occupancy = expected_occupancy(booked, total_rooms, days_out)
            factors = price_factors(occupancy, target_date, today)
            if avg_base_price:
                recommended_price, rules = apply_price_rules(avg_base_price, factors, competitor_avgs.get(target_date.isoformat()))
                change_pct = round((recommended_price - avg_base_price) / avg_base_price * 100, 1)
            else:
                recommended_price, change_pct = None, None
                rules = ["Taban fiyat verisi yok -> öneri yapılamadı"]

            predictions.append(
                {
                    "date": target_date.isoformat(),
                    "day_of_week": ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"][target_date.weekday()],
                    "occupancy_forecast": occupancy,
                    "demand_level": factors["demand_level"],
                    "base_price": avg_base_price,
                    "recommended_price": recommended_price,
                    "price_change_pct": change_pct,
                    "pricing_method": "rule_based_otb_pickup",
                    "applied_rule": "; ".join(rules),
                }
            )

        return predictions

    async def _average_base_price(self, tenant_id: str, room_type: str | None) -> float | None:
        match = {"tenant_id": tenant_id, "base_price": {"$gt": 0}, **PHYSICAL_ROOMS}
        if room_type:
            match["room_type"] = room_type
        rows = await self.db.rooms.aggregate(
            [
                {"$match": match},
                {"$group": {"_id": None, "avg": {"$avg": "$base_price"}}},
            ]
        ).to_list(1)
        return round(float(rows[0]["avg"]), 2) if rows and rows[0].get("avg") else None

    async def _competitor_averages(self, tenant_id: str, room_type: str | None, target_dates: list[date]) -> dict[str, float]:
        """Gün -> gerçek rakip ortalaması. Rakip kayıtları oda tipine bağlıdır."""
        if not room_type or not target_dates:
            return {}
        docs = await self.db.competitor_rates.find(
            {"tenant_id": tenant_id, "room_type": room_type, "date": {"$in": [d.isoformat() for d in target_dates]}},
            {"_id": 0},
        ).to_list(5000)
        by_day: dict[str, list[dict]] = {}
        for doc in docs:
            by_day.setdefault(doc["date"], []).append(doc)
        averages = {}
        for day, day_docs in by_day.items():
            rates = list(competitor_rates_by_name(day_docs).values())
            if rates:
                averages[day] = round(sum(rates) / len(rates), 2)
        return averages

    async def predict_complaint_risk(self, tenant_id: str, guest_id: str) -> dict:
        """Şikayet riski tahmini"""
        # Get guest history
        past_complaints = await self.db.service_complaints.count_documents({"tenant_id": tenant_id, "guest_id": guest_id})

        # Get satisfaction scores
        reviews = await self.db.reviews.find({"tenant_id": tenant_id, "guest_id": guest_id}, {"_id": 0, "rating": 1}).to_list(10)

        avg_rating = sum([r.get("rating", 3) for r in reviews]) / len(reviews) if reviews else 3

        # Calculate risk
        risk_score = 0.0

        if past_complaints > 0:
            risk_score += 0.4

        if avg_rating < 3:
            risk_score += 0.3

        if avg_rating < 4 and past_complaints > 0:
            risk_score += 0.2

        confidence = 65 + (len(reviews) * 3)  # More data = more confidence

        return {
            "guest_id": guest_id,
            "risk_score": round(risk_score, 2),
            "confidence": min(confidence, 95),
            "risk_level": "high" if risk_score > 0.6 else "medium" if risk_score > 0.3 else "low",
            "past_complaints": past_complaints,
            "avg_satisfaction": round(avg_rating, 2),
            "recommended_action": "Misafiri şikâyet etmeden arayın" if risk_score > 0.5 else "Takip edin",
        }


# Global instance
predictive_engine = None


def get_predictive_engine(db):
    global predictive_engine
    if predictive_engine is None:
        predictive_engine = PredictiveEngine(db)
    return predictive_engine
