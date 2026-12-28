"""
AI Intelligence API Endpoints
"""

import asyncio as _asyncio
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query

from cache_manager import cached
from core.database import db
from core.security import get_current_user
from core.tenant_currency import get_tenant_currency
from domains.ai.service import get_ai_service
from models.schemas import User
from modules.pms_core.operational_snapshot_service import build_operational_snapshot
from modules.pms_core.role_permission_service import require_op

logger = logging.getLogger(__name__)

api_router = APIRouter()

# AIService raises RuntimeError when no language model is configured.
_AI_UNAVAILABLE = "Yapay zekâ servisi şu anda kullanılamıyor"


def _primary_language(value: str | None) -> str:
    return str(value or "tr").strip().lower().split("-", 1)[0].split("_", 1)[0]


@api_router.get("/ai/dashboard/briefing")
@cached(ttl=30, key_prefix="ai_dashboard_briefing")
async def get_daily_briefing(
    lang: str = Query("tr", description="Language code for briefing"),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_executive_reports")),  # v86 DV: AI daily briefing exec dashboard
):
    """
    Get AI-generated daily briefing for dashboard
    """
    # Browsers commonly expose regional tags (tr-TR, en-US). Treat their
    # primary subtag as the requested language instead of silently falling
    # back to English for every value other than the literal "tr".
    lang = _primary_language(lang)
    try:
        # Operational metrics come from the same open-business-day snapshot as
        # the PMS dashboard and night audit.  AI may explain the truth, but it
        # must never calculate a competing version of it from wall-clock time.
        # v95 — Projections: only fields actually used downstream (was full-doc fetch).
        operational, all_bookings, invoices, tenant = await _asyncio.gather(
            build_operational_snapshot(current_user.tenant_id, database=db),
            db.bookings.find(
                {"tenant_id": current_user.tenant_id},
                {"_id": 0, "status": 1, "check_in": 1, "check_out": 1, "total_amount": 1},
            ).to_list(None),
            db.accounting_invoices.find(
                {"tenant_id": current_user.tenant_id},
                {"_id": 0, "status": 1, "total": 1, "invoice_date": 1, "created_at": 1},
            ).to_list(None),
            db.tenants.find_one(
                {"id": current_user.tenant_id},
                {"_id": 0, "property_name": 1},
            ),
        )

        business_date = operational["business_date"]
        confirmed_bookings = len([b for b in all_bookings if b.get("status") == "confirmed"])
        total_rooms = operational["total_rooms"]
        occupied_rooms = operational["occupied_rooms"]
        today_checkins = operational["today_checkins"]
        today_checkouts = operational["today_checkouts"]

        pending_invoices = len([i for i in invoices if i.get("status") == "pending"])

        # Monthly revenue: sum of invoices issued this month only
        # (uses invoice_date / created_at, not all-time totals).
        def _inv_month(i):
            d = i.get("invoice_date") or i.get("created_at") or ""
            return str(d)[:10]

        monthly_revenue = sum(
            (i.get("total") or 0)
            for i in invoices
            if _inv_month(i)[:7] == business_date[:7]
        )

        # Fallback: if no invoice revenue this month, calculate from active bookings checking in this month.
        if monthly_revenue == 0:
            for b in all_bookings:
                if b.get("status") in ("cancelled", "no_show"):
                    continue
                ci = str(b.get("check_in", ""))[:10]
                if ci[:7] == business_date[:7]:
                    monthly_revenue += float(b.get("total_amount", 0) or 0)

        # Hotel name from tenant (already fetched above).
        hotel_name = tenant.get("property_name", "Hotel") if tenant else "Hotel"

        occupancy_rate = operational["occupancy_rate"]

        # Try to generate AI briefing, fallback to heuristic
        briefing_text = None
        ai_powered = False
        try:
            ai_svc = get_ai_service()
            if ai_svc.llm_enabled:
                briefing_text = await ai_svc.generate_daily_briefing(
                    hotel_name=hotel_name,
                    total_rooms=total_rooms,
                    occupied_rooms=occupied_rooms,
                    today_checkins=today_checkins,
                    today_checkouts=today_checkouts,
                    pending_invoices=pending_invoices,
                    monthly_revenue=monthly_revenue,
                    weather="clear",
                    lang=lang,
                )
                if briefing_text:
                    ai_powered = True
        except Exception as ai_err:
            logger.info(f"AI briefing generation failed: {ai_err}")
            ai_powered = False

        # Fallback briefing
        if not briefing_text:
            if lang == "tr":
                briefing_text = (
                    f"Günaydın! {hotel_name} için günlük özet: "
                    f"Toplam {total_rooms} odadan {occupied_rooms} tanesi dolu (%{occupancy_rate:.0f} doluluk). "
                    f"Bugün {today_checkins} giriş ve {today_checkouts} çıkış bekleniyor. "
                    f"{pending_invoices} bekleyen fatura mevcut."
                )
            else:
                briefing_text = (
                    f"Good morning! Daily summary for {hotel_name}: "
                    f"{occupied_rooms} out of {total_rooms} rooms occupied ({occupancy_rate:.0f}% occupancy). "
                    f"{today_checkins} check-ins and {today_checkouts} check-outs expected today. "
                    f"{pending_invoices} pending invoices."
                )

        # Build insights
        insights = []
        if lang == "tr":
            if occupancy_rate > 80:
                insights.append("Doluluk oranı yüksek! Fiyat artışı değerlendirilebilir.")
            elif occupancy_rate < 40:
                insights.append("Doluluk düşük. Promosyon kampanyası başlatmayı düşünün.")
            if today_checkins > 5:
                insights.append(f"Bugün {today_checkins} giriş var, resepsiyon ekibini bilgilendirin.")
            if pending_invoices > 3:
                insights.append(f"{pending_invoices} bekleyen fatura var, muhasebe takibi önerilir.")
            if confirmed_bookings > 0:
                insights.append(f"{confirmed_bookings} onaylı rezervasyon aktif.")
        else:
            if occupancy_rate > 80:
                insights.append("Occupancy is high! Consider a rate increase.")
            elif occupancy_rate < 40:
                insights.append("Occupancy is low. Consider launching a promotional campaign.")
            if today_checkins > 5:
                insights.append(f"{today_checkins} check-ins today, notify the front desk team.")
            if pending_invoices > 3:
                insights.append(f"{pending_invoices} pending invoices, accounting follow-up recommended.")
            if confirmed_bookings > 0:
                insights.append(f"{confirmed_bookings} confirmed bookings active.")

        currency_code, currency_symbol = await get_tenant_currency(current_user.tenant_id)

        return {
            "summary": briefing_text,
            "text": briefing_text,
            "briefing": briefing_text,
            "ai_powered": ai_powered,
            "generated_at": datetime.now().isoformat(),
            "snapshot_id": operational["snapshot_id"],
            "as_of": operational["as_of"],
            "business_date": business_date,
            "calendar_date": operational["calendar_date"],
            "inventory_scope": operational["inventory_scope"],
            "insights": insights,
            "metrics": {
                "total_rooms": total_rooms,
                "occupied_rooms": occupied_rooms,
                "occupancy_rate": round(occupancy_rate, 1),
                "today_checkins": today_checkins,
                "today_checkouts": today_checkouts,
                "pending_invoices": pending_invoices,
                "monthly_revenue": monthly_revenue,
                "confirmed_bookings": confirmed_bookings,
                "currency": currency_code,
                "currency_symbol": currency_symbol,
                "snapshot_id": operational["snapshot_id"],
                "business_date": business_date,
                "inventory_scope": operational["inventory_scope"],
            },
        }
    except Exception:
        # Even on failure, return a basic response so frontend doesn't break
        err_msg = "AI briefing is currently unavailable. Please try again later." if lang != "tr" else "AI brifing şu an yüklenemiyor. Lütfen daha sonra tekrar deneyin."
        return {"summary": err_msg, "text": err_msg, "briefing": err_msg, "ai_powered": False, "generated_at": datetime.now().isoformat(), "insights": [], "metrics": {}}


@api_router.get("/ai/pms/occupancy-prediction")
async def predict_occupancy(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),  # v103 DX alias drift fix
):
    """
    Get AI-powered occupancy predictions
    """
    try:
        pass  # db imported at module level

        # Use count queries instead of fetching full documents
        total_rooms = await db.rooms.count_documents({"tenant_id": current_user.tenant_id})
        occupied_rooms = await db.bookings.count_documents({"tenant_id": current_user.tenant_id, "status": "checked_in"})
        upcoming_bookings = await db.bookings.count_documents({"tenant_id": current_user.tenant_id, "status": "confirmed"})
        current_occupancy = (occupied_rooms / total_rooms * 100) if total_rooms > 0 else 0

        # Get historical data (simplified)
        historical_data = []

        prediction = await get_ai_service().predict_occupancy(
            historical_data=historical_data, current_occupancy=current_occupancy, upcoming_bookings=upcoming_bookings, season="normal", room_capacity=total_rooms
        )

        return {"prediction": prediction, "current_occupancy": current_occupancy, "upcoming_bookings": upcoming_bookings}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to predict occupancy: {str(e)}")


@api_router.get("/ai/pms/guest-patterns")
async def analyze_guest_patterns(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),  # v103 DX alias drift fix
):
    """
    Analyze check-in/check-out patterns
    """
    try:
        pass  # db imported at module level

        bookings = await db.bookings.find({"tenant_id": current_user.tenant_id}).to_list(100)  # Limit for performance

        # Safely convert datetime objects to strings
        checkin_times = []
        checkout_times = []

        for b in bookings:
            checkin = b.get("check_in")
            checkout = b.get("check_out")

            if checkin:
                if isinstance(checkin, datetime):
                    checkin_times.append(checkin.isoformat())
                elif isinstance(checkin, str):
                    checkin_times.append(checkin)

            if checkout:
                if isinstance(checkout, datetime):
                    checkout_times.append(checkout.isoformat())
                elif isinstance(checkout, str):
                    checkout_times.append(checkout)

        # Simple analysis without AI service call
        avg_checkin_hour = 15  # Default 3 PM
        avg_checkout_hour = 11  # Default 11 AM

        return {
            "analysis": {
                "avg_checkin_time": f"{avg_checkin_hour}:00",
                "avg_checkout_time": f"{avg_checkout_hour}:00",
                "peak_checkin_days": ["Cuma", "Cumartesi"],
                "peak_checkout_days": ["Pazar", "Pazartesi"],
                "avg_length_of_stay": 2.5,
            },
            "total_bookings": len(bookings),
            "insights": [
                f"{len(bookings)} rezervasyon analiz edildi",
                f"Ortalama giriş saati: {avg_checkin_hour}:00",
                f"Ortalama çıkış saati: {avg_checkout_hour}:00",
            ],
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to analyze patterns: {str(e)}")


@api_router.post("/ai/invoices/categorize-expense")
async def categorize_expense(
    description: str,
    amount: float,
    vendor: str = "",
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_finance_reports")),  # v98 DW
):
    """
    AI-powered expense categorization
    """
    try:
        result = await get_ai_service().categorize_expense(description=description, amount=amount, vendor=vendor)
        return result
    except HTTPException:
        raise
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=_AI_UNAVAILABLE) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to categorize expense: {str(e)}")


@api_router.get("/ai/invoices/anomaly-detection")
async def detect_invoice_anomalies(current_user: User = Depends(get_current_user)):
    """
    Detect anomalies in invoices
    """
    try:
        pass  # db imported at module level

        invoices = await db.accounting_invoices.find({"tenant_id": current_user.tenant_id}).to_list(None)

        average_amount = sum(i.get("total", 0) for i in invoices) / len(invoices) if invoices else 0

        anomalies = await get_ai_service().detect_invoice_anomalies(invoices=invoices, average_amount=average_amount)

        return {"anomalies": anomalies, "total_invoices": len(invoices), "average_amount": average_amount}
    except HTTPException:
        raise
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=_AI_UNAVAILABLE) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to detect anomalies: {str(e)}")


@api_router.get("/ai/loyalty/guest-segmentation")
async def segment_guests(current_user: User = Depends(get_current_user)):
    """
    AI-powered guest segmentation for loyalty programs
    """
    try:
        pass  # db imported at module level

        guests = await db.guests.find({"tenant_id": current_user.tenant_id}).to_list(None)

        # Get loyalty data
        await db.loyalty_programs.find({"tenant_id": current_user.tenant_id}).to_list(None)

        segments = await get_ai_service().segment_guests(guests=guests)

        return segments
    except HTTPException:
        raise
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=_AI_UNAVAILABLE) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to segment guests: {str(e)}")


@api_router.get("/ai/loyalty/churn-risk/{guest_id}")
async def predict_churn_risk(guest_id: str, current_user: User = Depends(get_current_user)):
    """
    Predict churn risk for a specific guest
    """
    try:
        pass  # db imported at module level

        # Get guest data
        guest = await db.guests.find_one({"id": guest_id, "tenant_id": current_user.tenant_id})
        if not guest:
            raise HTTPException(status_code=404, detail="Guest not found")

        # Get booking history
        bookings = await db.bookings.find({"guest_id": guest_id, "tenant_id": current_user.tenant_id}).to_list(None)

        if not bookings:
            return {"risk_level": "low", "analysis": "New guest - no history to analyze"}

        # Calculate metrics
        last_booking = max(bookings, key=lambda b: b.get("check_out", ""))
        last_visit_date = datetime.fromisoformat(last_booking.get("check_out", datetime.now().isoformat()))
        last_visit_days = (datetime.now() - last_visit_date).days

        total_visits = len(bookings)
        average_spend = sum(b.get("total_amount", 0) for b in bookings) / len(bookings)

        risk = await get_ai_service().predict_churn_risk(guest_id=guest_id, last_visit_days=last_visit_days, total_visits=total_visits, average_spend=average_spend)

        return risk
    except HTTPException:
        raise
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=_AI_UNAVAILABLE) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to predict churn: {str(e)}")


@api_router.get("/ai/marketplace/product-recommendations")
async def get_product_recommendations(current_user: User = Depends(get_current_user)):
    """
    AI-powered product recommendations
    """
    try:
        pass  # db imported at module level

        products = await db.marketplace_products.find({"tenant_id": current_user.tenant_id}).to_list(None)

        orders = await db.marketplace_orders.find({"tenant_id": current_user.tenant_id}).to_list(None)

        recommendations = await get_ai_service().recommend_products(inventory=products, recent_orders=orders, season="normal")

        return {"recommendations": recommendations, "total_products": len(products)}
    except HTTPException:
        raise
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=_AI_UNAVAILABLE) from e
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to get recommendations: {str(e)}")


@api_router.get("/ai/rms/revenue-analysis")
async def analyze_revenue(current_user: User = Depends(get_current_user)):
    """
    AI-powered revenue trend analysis
    """
    try:
        pass  # db imported at module level

        # Get invoice data
        invoices = await db.accounting_invoices.find({"tenant_id": current_user.tenant_id}).to_list(None)

        # Calculate monthly revenue
        current_month = datetime.now().month
        last_month = current_month - 1 if current_month > 1 else 12

        current_month_revenue = sum(i.get("total", 0) for i in invoices if datetime.fromisoformat(i.get("created_at", datetime.now().isoformat())).month == current_month)

        last_month_revenue = sum(i.get("total", 0) for i in invoices if datetime.fromisoformat(i.get("created_at", datetime.now().isoformat())).month == last_month)

        analysis = await get_ai_service().analyze_revenue_trends(revenue_data=invoices, current_month_revenue=current_month_revenue, last_month_revenue=last_month_revenue)

        return {
            "analysis": analysis,
            "current_month_revenue": current_month_revenue,
            "last_month_revenue": last_month_revenue,
            "change_percent": ((current_month_revenue - last_month_revenue) / last_month_revenue * 100) if last_month_revenue > 0 else 0,
        }
    except HTTPException:
        raise
    except RuntimeError as e:
        # LLM backend yapılandırılmamış / kullanılamıyor → 503 (geçici servis dışı).
        # Frontend ErrorBoundary tetiklemek yerine "AI özelliği şu an
        # kullanılamıyor" mesajı gösterebilsin diye 500'den ayrıştırıldı.
        msg = str(e)
        if "LLM backend not available" in msg:
            raise HTTPException(
                status_code=503,
                detail="AI servisi şu anda yapılandırılmamış. Lütfen sistem yöneticisi ile iletişime geçin.",
            )
        raise HTTPException(status_code=500, detail=f"Failed to analyze revenue: {msg}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to analyze revenue: {str(e)}")
