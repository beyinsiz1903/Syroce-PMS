"""KBS (Konaklama Bildirim Sistemi) — Kullanıcı oturumu tabanlı uçlar.

Bu router, masaüstü/yardımcı KBS uygulamasının PMS otel kullanıcısının
kendi e-posta + şifre bilgileriyle (POST /api/auth/login) giriş yapıp
dönen JWT token'ı ile çalışmasını sağlar. Her otel için ayrı API key
dağıtmaya gerek yoktur — tenant_id, oturumdaki kullanıcıdan otomatik
çözülür ve kullanıcı sadece kendi otelinin verisini görür.

Endpoint'ler (legacy / pull-mark akışı):
  GET  /api/kbs/guests             — bir günün KBS'ye girecek misafirleri
  POST /api/kbs/report             — gönderim işareti (rapor kaydı)
  GET  /api/kbs/reports            — geçmiş raporlar
  GET  /api/kbs/reports/{id}       — rapor detayı

Endpoint'ler (Faz 1 — kuyruk altyapısı, agent uygulaması için):
  POST /api/kbs/queue              — bildirim kuyruğa ekle (idempotent)
  GET  /api/kbs/queue              — kuyruk listele + stat'lar
  GET  /api/kbs/queue/stream       — SSE: yeni iş bildirimlerini push olarak al
  POST /api/kbs/queue/{id}/claim   — atomik lease (worker iş alır)
  POST /api/kbs/queue/{id}/complete — başarı + KBS referans no
  POST /api/kbs/queue/{id}/fail    — hata + exp. backoff retry / dead
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, SecretStr

from core.audit import log_audit_event
from core.business_date_service import ensure_business_date_initialized
from core.database import db
from core.kbs_payload_builder import build_kbs_payload_snapshot, resolve_booking_room_number
from core.kbs_payload_validation import validate_kbs_payload
from core.reservation_occupancy import individual_guest_departure
from core.security import get_current_user
from core.tenant_db import tenant_context
from infra.kbs_queue_pubsub import kbs_queue_pubsub
from models.schemas import User
from modules.pms_core.role_permission_service import require_op  # v98 DW
from shared_kernel.idempotency import (
    claim_idempotency,
    complete_idempotency,
    get_idempotency_key,
    release_idempotency,
)

logger = logging.getLogger("routers.kbs")

router = APIRouter(prefix="/api/kbs", tags=["KBS"])


def _check_background_context(request: Request, user: User, *, required: bool = False) -> None:
    """Pin cookie-authenticated background work to the explicitly enabled account.

    The extension never receives a bearer token. A login/tenant switch in another
    tab must not redirect its next claim or receipt to the newly logged-in user.
    These headers are assertions, NOT authentication or permission grants.
    """
    present = any(name in request.headers for name in (
        "x-kbs-background", "x-kbs-tenant", "x-kbs-user",
    ))
    if not required and not present:
        return
    if (
        request.headers.get("x-kbs-background") != "1"
        or not user.tenant_id
        or request.headers.get("x-kbs-tenant") != str(user.tenant_id)
        or request.headers.get("x-kbs-user") != str(user.id)
    ):
        raise HTTPException(403, "kbs_background_context_changed")


async def get_kbs_worker_user(request: Request, user: User = Depends(get_current_user)) -> User:
    _check_background_context(request, user)
    return user


@router.get("/background/context")
async def kbs_background_context(
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),
):
    """Read-only authorization check; no credentials or guest data in response."""
    _check_background_context(request, current_user, required=True)
    if _kbs_test_mode():
        raise HTTPException(423, "kbs_background_test_mode")
    await _reject_external_cloud_worker(current_user.tenant_id)
    return {"tenant_id": current_user.tenant_id, "user_id": current_user.id}


@router.get("/background/jobs")
async def kbs_background_jobs(
    request: Request,
    after_created: str | None = Query(None, max_length=40),
    after_id: str | None = Query(None, pattern=r"^[A-Za-z0-9_-]{1,120}$"),
    limit: int = Query(20, ge=1, le=20),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),
):
    """Fair, metadata-only feed. Payload is rebuilt only by the atomic claim.

    Advancing past a blocked checkout prevents it from starving later check-ins.
    The client wraps to the beginning after an empty page, including backoff jobs
    which became eligible since its previous pass.
    """
    _check_background_context(request, current_user, required=True)
    if _kbs_test_mode():
        raise HTTPException(423, "kbs_background_test_mode")
    await _reject_external_cloud_worker(current_user.tenant_id)
    if bool(after_created) != bool(after_id):
        raise HTTPException(422, "kbs_background_invalid_cursor")
    if after_created:
        try:
            parsed = datetime.fromisoformat(after_created.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                raise ValueError("timezone required")
        except ValueError as exc:
            raise HTTPException(422, "kbs_background_invalid_cursor") from exc
    now_iso = _iso(_now())
    query = {
        "tenant_id": current_user.tenant_id,
        "_kind": QUEUE_KIND,
        "delivery_uncertain": {"$ne": True},
        "$or": [
            {"status": "pending", "$or": [
                {"next_retry_at": None}, {"next_retry_at": {"$exists": False}},
                {"next_retry_at": {"$lte": now_iso}},
            ]},
            {"status": "in_progress", "leased_until": {"$lt": now_iso}},
        ],
    }
    if after_created:
        query["$and"] = [{"$or": [
            {"created_at": {"$gt": after_created}},
            {"created_at": after_created, "id": {"$gt": after_id}},
        ]}]
    with tenant_context(current_user.tenant_id):
        rows = await db.kbs_reports.find(
            query, {"_id": 0, "id": 1, "created_at": 1},
        ).sort([("created_at", 1), ("id", 1)]).to_list(limit)
    return {
        "jobs": [{"id": row["id"], "created_at": row["created_at"]} for row in rows],
        "cursor": {"created_at": rows[-1]["created_at"], "id": rows[-1]["id"]} if rows else None,
    }


def _kbs_test_mode() -> bool:
    """KBS_TEST_MODE=1 → reference 'TEST-' ile başlamayan complete'ler reddedilir,
    booking üzerine kbs_test=true bayrağı yazılır."""
    return os.environ.get("KBS_TEST_MODE", "0") == "1"


def _kbs_extension_dir() -> Path:
    """KBS tarayıcı eklentisi kaynak klasörü (repo kökündeki extension/).

    KBS_EXTENSION_DIR env'i ile override edilebilir (test/farklı dağıtım için).
    """
    override = os.environ.get("KBS_EXTENSION_DIR")
    if override:
        return Path(override)
    # backend/routers/kbs.py -> repo kökü/extension
    return Path(__file__).resolve().parent.parent.parent / "extension"


def _kbs_extension_archive() -> Path:
    """Production image'e gomulen, deterministik KBS eklenti arsivi.

    Backend container'i yalniz ``backend/`` build context'inden olusturulur;
    bu nedenle repo kokundeki ``extension/`` klasoru production imajinda
    bulunmaz. Release sirasinda uretilen arsiv backend asset'i olarak imaja
    girer. Ortam degiskeni operasyonel override/test icin korunur.
    """
    override = os.environ.get("KBS_EXTENSION_ARCHIVE")
    if override:
        return Path(override)
    return Path(__file__).resolve().parent.parent / "assets" / "syroce-kbs-eklentisi.zip"


@router.get("/extension/download")
async def download_kbs_extension(
    current_user: User = Depends(get_current_user),
):
    """KBS tarayıcı eklentisini tek bir ZIP olarak indir.

    Resepsiyon bilgisayarlarına kurulum için kullanılır (Chrome/Edge →
    Eklentiler → Geliştirici modu → Paketlenmemiş yükle → açılan klasör).
    Eklenti yalnızca transport kodu içerir; sır/secret taşımaz. Oturum açmış
    her kullanıcı indirebilir. ZIP, canlı extension/ klasöründen üretilir
    (bayatlama yok); yalnızca bilinen güvenli uzantılar paketlenir.
    """
    import io
    import zipfile

    archive = _kbs_extension_archive()
    if archive.is_file():
        content = archive.read_bytes()
        try:
            with zipfile.ZipFile(io.BytesIO(content), "r") as zf:
                names = zf.namelist()
                if not names or "syroce-kbs-eklentisi/manifest.json" not in names:
                    raise zipfile.BadZipFile("manifest missing")
        except (OSError, zipfile.BadZipFile) as exc:
            logger.error("KBS extension archive is invalid: %s", exc)
            raise HTTPException(503, "Eklenti paketi gecici olarak kullanilamiyor") from exc
        return Response(
            content=content,
            media_type="application/zip",
            headers={
                "Content-Disposition": 'attachment; filename="syroce-kbs-eklentisi.zip"',
                "Cache-Control": "no-store",
                "Content-Length": str(len(content)),
            },
        )

    ext_dir = _kbs_extension_dir()
    if not ext_dir.is_dir():
        raise HTTPException(404, "Eklenti paketi sunucuda bulunamadı")

    allowed_suffixes = {".js", ".json", ".html", ".css", ".md", ".png", ".svg"}
    buf = io.BytesIO()
    file_count = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(ext_dir.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in allowed_suffixes:
                continue
            if "tests" in path.relative_to(ext_dir).parts:
                continue
            arcname = "syroce-kbs-eklentisi/" + path.relative_to(ext_dir).as_posix()
            zf.write(path, arcname)
            file_count += 1
    if file_count == 0:
        raise HTTPException(404, "Eklenti dosyaları bulunamadı")
    buf.seek(0)
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="syroce-kbs-eklentisi.zip"',
            "Cache-Control": "no-store",
        },
    )


async def _raise_kbs_alert(
    tenant_id: str,
    *,
    kind: str,
    job: dict,
    error: str = "",
) -> None:
    """Dead-letter / kritik durum alarmı üret. db.kbs_alerts'e kayıt ekler.

    GM dashboard ileride bu collection'ı izleyecek; şimdilik kayıt + log.
    Hata fırlatmaz (alarm sistemi ana akışı etkilememeli).
    """
    try:
        await db.kbs_alerts.insert_one(
            {
                "id": str(uuid.uuid4()),
                "tenant_id": tenant_id,
                "kind": kind,  # "dead_letter" | "missing_data" | "max_attempts"
                "job_id": job.get("id"),
                "booking_id": job.get("booking_id"),
                "guest_name": (job.get("payload") or {}).get("guest_name", ""),
                "room_number": (job.get("payload") or {}).get("room_number", ""),
                "action": job.get("action"),
                "attempts": job.get("attempts"),
                "last_error": error or job.get("last_error"),
                "worker_id": job.get("worker_id"),
                "created_at": _now_iso(),
                "acknowledged": False,
            }
        )
        logger.warning(
            "KBS alert raised: tenant=%s kind=%s booking=%s err=%s",
            tenant_id,
            kind,
            job.get("booking_id"),
            error,
        )
    except Exception as e:
        logger.warning("KBS alert insert failed: %s", e)


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _uuid() -> str:
    return str(uuid.uuid4())


@router.get("/guests")
async def kbs_guest_list(
    date: str | None = Query(None, description="YYYY-MM-DD (varsayılan: bugün)"),
    status: str | None = Query(None, description="Booking status filtresi"),
    limit: int = Query(200, le=500),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("checkin")),  # identity data: arrivals staff only
):
    """KBS bildirimine girecek misafir listesi (oturumdaki kullanıcının oteli için)."""
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    if date:
        target_date = date
    else:
        business_date = await ensure_business_date_initialized(db, tenant_id)
        target_date = business_date["business_date"]
    status_filter = [status] if status else ["checked_in", "confirmed", "guaranteed"]
    start_of_day = target_date + "T00:00:00"
    end_of_day = target_date + "T23:59:59"

    booking_windows: list[dict] = []
    if "checked_in" in status_filter:
        # A guest who remains in-house belongs to the current PMS business day
        # even when the original arrival happened on an earlier calendar day.
        booking_windows.append(
            {
                "status": "checked_in",
                "check_in": {"$lte": end_of_day},
                "check_out": {"$gte": start_of_day},
            }
        )
    arrival_statuses = [item for item in status_filter if item != "checked_in"]
    if arrival_statuses:
        booking_windows.append(
            {
                "status": {"$in": arrival_statuses},
                "check_in": {"$gte": start_of_day, "$lte": end_of_day},
            }
        )
    if status is None:
        # A delivery remains operational history even after the guest checks
        # out. Keep reports completed on the selected PMS business date in
        # the Sent tab; otherwise the successful record disappears while an
        # older failed queue attempt can still be visible.
        booking_windows.append(
            {
                "kbs_reported": True,
                "kbs_test": {"$ne": True},
                "kbs_reported_at": {"$gte": start_of_day, "$lte": end_of_day},
            }
        )
        booking_windows.append(
            {
                "kbs_checkout_reported": True,
                "kbs_checkout_test": {"$ne": True},
                "kbs_checkout_reported_at": {"$gte": start_of_day, "$lte": end_of_day},
            }
        )

    with tenant_context(tenant_id):
        bookings = (
            await db.bookings.find(
                {
                    "tenant_id": tenant_id,
                    "$or": booking_windows,
                },
                {
                    "_id": 0,
                    "id": 1,
                    "guest_id": 1,
                    "guest_name": 1,
                    "guest_email": 1,
                    "guest_phone": 1,
                    "room_id": 1,
                    "room_number": 1,
                    "check_in": 1,
                    "check_out": 1,
                    "primary_guest_checkout": 1,
                    "adults": 1,
                    "children": 1,
                    "status": 1,
                    "confirmation_code": 1,
                    "kbs_reported": 1,
                    "kbs_reported_at": 1,
                    "kbs_reference": 1,
                    "kbs_test": 1,
                    "kbs_checkout_reported": 1,
                    "kbs_checkout_reported_at": 1,
                    "kbs_checkout_reference": 1,
                    "kbs_checkout_test": 1,
                },
            )
            .sort("check_in", 1)
            .to_list(limit)
        )

        booking_ids = [b["id"] for b in bookings]
        booking_guest_links: list[dict] = []
        booking_guests_collection = getattr(db, "booking_guests", None)
        if booking_ids and booking_guests_collection is not None:
            booking_guest_links = await booking_guests_collection.find(
                {
                    "tenant_id": tenant_id,
                    "booking_id": {"$in": booking_ids},
                },
                {"_id": 0, "booking_id": 1, "guest_id": 1, "checkout_date": 1, "checkout_business_date": 1},
            ).to_list(limit * 10)
        links_by_booking: dict[str, list[dict]] = {}
        for link in booking_guest_links:
            if link.get("guest_id"):
                links_by_booking.setdefault(str(link.get("booking_id")), []).append(link)

        guest_ids = [b.get("guest_id") for b in bookings if b.get("guest_id")]
        guest_ids.extend(link.get("guest_id") for link in booking_guest_links if link.get("guest_id"))
        guest_ids = list(dict.fromkeys(guest_ids))
        guest_map: dict[str, dict] = {}
        if guest_ids:
            from security.encrypted_lookup import decrypt_guest_doc

            async for g in db.guests.find(
                {"tenant_id": tenant_id, "id": {"$in": guest_ids}},
                {
                    "_id": 0,
                    "id": 1,
                    "name": 1,
                    "full_name": 1,
                    "first_name": 1,
                    "last_name": 1,
                    "nationality": 1,
                    "id_type": 1,
                    "id_number": 1,
                    "passport_number": 1,
                    "birth_date": 1,
                    "date_of_birth": 1,
                    "gender": 1,
                    "address": 1,
                    "father_name": 1,
                    "mother_name": 1,
                    "birth_place": 1,
                },
            ):
                guest_map[g["id"]] = decrypt_guest_doc(g)

        queue_rows = []
        if booking_ids:
            queue_rows = await db.kbs_reports.find(
                {
                    "_kind": QUEUE_KIND,
                    "tenant_id": tenant_id,
                    "booking_id": {"$in": booking_ids},
                    "status": "done",
                    "kbs_test": {"$ne": True},
                },
                {"_id": 0},
            ).sort("completed_at", -1).to_list(limit * 10)
        receipts: dict[tuple[str, str, str], dict] = {}
        for job in queue_rows:
            key = (str(job.get("booking_id")), str(job.get("guest_id")), str(job.get("action")))
            receipts.setdefault(key, job)

        delivery_rows: list[dict] = []
        for b in bookings:
            b["room_number"] = await resolve_booking_room_number(db, tenant_id, b)
            occupants = [(b.get("guest_id"), None)]
            occupants.extend(
                (link.get("guest_id"), link)
                for link in links_by_booking.get(str(b["id"]), [])
                if link.get("guest_id") != b.get("guest_id")
            )
            for guest_id, guest_link in occupants:
                if not guest_id:
                    continue
                row = dict(b)
                g = guest_map.get(guest_id, {})
                row["guest_id"] = guest_id
                departed_at, departure_day = individual_guest_departure(b, guest_id, guest_link)
                if departed_at:
                    row["check_out"] = departed_at
                if guest_id != b.get("guest_id"):
                    row["guest_name"] = str(g.get("name") or g.get("full_name") or "").strip() or " ".join(
                        part for part in (str(g.get("first_name") or "").strip(), str(g.get("last_name") or "").strip()) if part
                    )
                row["nationality"] = g.get("nationality", "")
                row["id_type"] = g.get("id_type", "")
                row["id_number"] = g.get("id_number", "")
                row["passport_number"] = g.get("passport_number", "")
                row["birth_date"] = g.get("birth_date") or g.get("date_of_birth", "")
                row["gender"] = g.get("gender", "")
                row["address"] = g.get("address", "")
                row["father_name"] = g.get("father_name", "")
                row["mother_name"] = g.get("mother_name", "")
                row["birth_place"] = g.get("birth_place", "")
            # KBS ekraninin sekmeleri kalici teslimat kaydini esas alir.
            # Queue `done` durumu tek basina yeterli degildir (test/legacy
            # kayitlari olabilir); production complete akisi booking uzerine
            # kbs_reported bayragini yazar.
                checkin_receipt = receipts.get((str(b["id"]), str(guest_id), "checkin"))
                checkout_receipt = receipts.get((str(b["id"]), str(guest_id), "checkout"))
                is_primary = guest_id == b.get("guest_id")
                is_reported = bool(checkin_receipt) or (
                    is_primary and bool(b.get("kbs_reported")) and not bool(b.get("kbs_test"))
                )
                is_checkout_reported = bool(checkout_receipt) or (
                    is_primary and bool(b.get("kbs_checkout_reported")) and not bool(b.get("kbs_checkout_test"))
                )
                ready, _missing = validate_kbs_payload(row)
            # A checked-out booking may have been selected solely by the
            # checkout delivery window. Do not invent a pending check-in row
            # for it; only active arrivals/in-house stays or a durable
            # production check-in receipt belong in the check-in list.
                active_on_date = not departed_at or str(departure_day or departed_at)[:10] > target_date
                include_checkin = (active_on_date and b.get("status") in status_filter) or is_reported
                if include_checkin:
                    checkin_row = dict(row)
                    checkin_row["id"] = b["id"] if is_primary else f"{b['id']}:{guest_id}"
                    checkin_row["booking_id"] = b["id"]
                    checkin_row["kbs_action"] = "checkin"
                    checkin_row["kbs_status"] = "sent" if is_reported else "pending"
                    checkin_row["kbs_sent_at"] = (checkin_receipt or {}).get("completed_at") or (b.get("kbs_reported_at") if is_primary else None)
                    checkin_row["kbs_reference"] = (checkin_receipt or {}).get("kbs_reference") or (b.get("kbs_reference") if is_primary else None)
                    checkin_row["kbs_ready"] = ready
                    delivery_rows.append(checkin_row)

                if is_checkout_reported:
                    checkout_row = dict(row)
                    checkout_row["id"] = (
                        f"{b['id']}:checkout" if is_primary else f"{b['id']}:{guest_id}:checkout"
                    )
                    checkout_row["booking_id"] = b["id"]
                    checkout_row["kbs_action"] = "checkout"
                    checkout_row["kbs_status"] = "sent"
                    checkout_row["kbs_sent_at"] = (checkout_receipt or {}).get("completed_at") or (b.get("kbs_checkout_reported_at") if is_primary else None)
                    checkout_row["kbs_reference"] = (checkout_receipt or {}).get("kbs_reference") or (b.get("kbs_checkout_reference") if is_primary else None)
                    checkout_row["kbs_ready"] = ready
                    delivery_rows.append(checkout_row)

        bookings = delivery_rows

        reports = (
            await db.kbs_reports.find(
                {
                    "tenant_id": tenant_id,
                    "date": target_date,
                    "_kind": {"$ne": "queue_job"},
                },
                {"_id": 0},
            )
            .sort("created_at", -1)
            .to_list(50)
        )

    return {
        "date": target_date,
        "tenant_id": tenant_id,
        "guests": bookings,
        "guest_count": len(bookings),
        "ready_count": sum(1 for b in bookings if b.get("kbs_ready")),
        "missing_info_count": sum(1 for b in bookings if not b.get("kbs_ready")),
        "reports": reports,
        "report_count": len(reports),
    }


class KBSReportCreate(BaseModel):
    date: str
    booking_ids: list[str] = []
    notes: str = ""
    submission_reference: str = ""


@router.post("/report")
async def kbs_create_report(
    data: KBSReportCreate,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),  # v98 DW
):
    """KBS resmi servisine gönderim sonrası PMS'e işaret bırak."""
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    report_id = _uuid()
    report = {
        "_kind": REPORT_KIND,
        "id": report_id,
        "tenant_id": tenant_id,
        "date": data.date,
        "status": "submitted",
        "guest_count": len(data.booking_ids),
        "guest_ids": data.booking_ids,
        "notes": data.notes,
        "submission_reference": data.submission_reference,
        "submitted_by": f"user:{current_user.id}",
        "submitted_by_email": current_user.email,
        "created_at": _now_iso(),
    }
    with tenant_context(tenant_id):
        await db.kbs_reports.insert_one(report)
        if data.booking_ids:
            await db.bookings.update_many(
                {"tenant_id": tenant_id, "id": {"$in": data.booking_ids}},
                {
                    "$set": {
                        "kbs_reported": True,
                        "kbs_report_id": report_id,
                        "kbs_reported_at": _now_iso(),
                    }
                },
            )
    report.pop("_id", None)
    return {"ok": True, "report": report}


@router.get("/reports")
async def kbs_list_reports(
    date_from: str | None = Query(None),
    date_to: str | None = Query(None),
    limit: int = Query(100, le=500),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("checkin")),  # identity data: arrivals staff only
):
    """Geçmiş KBS raporları (oturumdaki kullanıcının oteli için)."""
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    q: dict = {"tenant_id": tenant_id, "_kind": {"$ne": "queue_job"}}
    if date_from or date_to:
        q["date"] = {}
        if date_from:
            q["date"]["$gte"] = date_from
        if date_to:
            q["date"]["$lte"] = date_to

    with tenant_context(tenant_id):
        docs = await db.kbs_reports.find(q, {"_id": 0}).sort("created_at", -1).to_list(limit)
    return {"reports": docs, "total": len(docs)}


@router.get("/reports/{report_id}")
async def kbs_get_report(
    report_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("checkin")),  # identity data: arrivals staff only
):
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    with tenant_context(tenant_id):
        doc = await db.kbs_reports.find_one(
            {
                "tenant_id": tenant_id,
                "id": report_id,
                "_kind": {"$ne": "queue_job"},
            },
            {"_id": 0},
        )
    if not doc:
        raise HTTPException(404, "KBS raporu bulunamadı")
    return {"report": doc}


@router.get("/me")
async def kbs_who_am_i(current_user: User = Depends(get_current_user)):
    """KBS uygulaması için 'login başarılı mı, hangi otele bağlıyım' kontrolü."""
    return {
        "user_id": current_user.id,
        "email": current_user.email,
        "full_name": getattr(current_user, "full_name", ""),
        "tenant_id": current_user.tenant_id,
        "role": getattr(current_user, "role", ""),
    }


# ============================================================
# Faz 1 — Kuyruk altyapısı (kbs_queue)
# ============================================================
# Atomik claim + lease + exponential-backoff retry pattern.
# Worker (agent app) login → POST /queue/{id}/claim → KBS'ye gönderir →
# başarıysa /complete, hata ise /fail çağırır. Lease süresi geçen
# in_progress kayıtlar yeniden claim edilebilir (stuck worker recovery).
# ============================================================

QUEUE_STATUSES = ("pending", "in_progress", "done", "failed", "dead")
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_LEASE_SECONDS = 300  # 5 dk

# Atlas tier 500-collection limit nedeniyle kuyruk işleri kbs_reports
# collection'ında `_kind: "queue_job"` discriminator'ı ile saklanır.
# Legacy raporlar `_kind: "report"` (yoksa null) ile işaretlenir.
QUEUE_KIND = "queue_job"
REPORT_KIND = "report"


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime) -> str:
    return dt.isoformat()


def _backoff_seconds(attempts: int) -> int:
    """Exp. backoff: 60s, 120s, 240s, 480s, 960s, cap 3600s."""
    base = 60 * (2 ** max(attempts - 1, 0))
    return min(base, 3600)


def _scrub(doc: dict | None) -> dict | None:
    if not doc:
        return doc
    doc.pop("_id", None)
    return doc


async def _build_payload_snapshot(
    tenant_id: str,
    booking_id: str,
    target_guest_id: str | None = None,
) -> tuple[dict, dict, dict]:
    """booking + guest verisini birleştirip snapshot çıkarır.

    Returns: (booking, guest, snapshot)
    Raises: HTTPException(404) if booking bulunamazsa.
    """
    booking, guest, snapshot = await build_kbs_payload_snapshot(
        db, tenant_id, booking_id, target_guest_id
    )
    if not booking:
        raise HTTPException(404, f"Rezervasyon bulunamadı: {booking_id}")
    return booking, guest, snapshot


def _is_permanent_kbs_error(error: str) -> bool:
    """Return True for errors that cannot heal through automatic retry.

    Network errors and server faults remain retryable. Input, identity,
    credential/configuration and HTTP 4xx failures require operator action;
    retrying them only sends the same rejected legal notification repeatedly.
    """
    normalized = str(error or "").strip().lower()
    if not normalized:
        return False
    permanent_prefixes = (
        "jandarma_girdihatasi",
        "jandarma_yetkihatasi",
        "jandarma_kullanicihatasi",
        "payload_incomplete",
        "unconfigured",
        "password_required",
        "confirmation_required",
        "endpoint_invalid",
        "endpoint_not_allowed",
        "bad_body",
        "invalid_",
        "missing_",
        "unsupported_",
        "foreign_guest_name_requires_surname",
    )
    if normalized.startswith(permanent_prefixes):
        return True
    if normalized.startswith("http 4"):
        return True
    # Jandarma'nın bu iki yanıtı ağ/aralıklı servis hatası değildir. Aynı
    # payload'u beş kez tekrar göndermek yasal bildirimi düzeltmez; biri zaten
    # kurumda açık kaydın bulunduğunu, diğeri ise taşınan bir alanın kurumun
    # şemasına sığmadığını bildirir. Operatör, güncel veriyi rehydrate eden
    # bilinçli yeniden deneme ile devam edebilir.
    return any(
        marker in normalized
        for marker in (
            "müşteri tesiste zaten kayıtlı",
            "musteri tesiste zaten kayitli",
            "string or binary data would be truncated",
        )
    )


# --- 1) Enqueue ---------------------------------------------


class KBSQueueEnqueue(BaseModel):
    booking_id: str = Field(..., min_length=1)
    guest_id: str | None = Field(None, min_length=1)
    action: str = Field("checkin", pattern="^(checkin|checkout)$")
    force: bool = False
    max_attempts: int = Field(DEFAULT_MAX_ATTEMPTS, ge=1, le=20)
    notes: str = ""


@router.post("/queue", status_code=201)
async def kbs_queue_enqueue(
    data: KBSQueueEnqueue,
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),  # KBS perm with legacy reports
):
    """Bildirimi kuyruğa ekle. Aynı (booking_id, action) için pending/in_progress
    iş varsa mevcut işi döner (idempotent), force=true ise yeni iş açar.

    Header `Idempotency-Key` (opsiyonel) verilirse aynı anahtarla gelen
    çağrılar aynı yanıtı döner (ağ retry koruması).

    Payload validation: TC misafir → id_number 11 hane; yabancı → passport.
    `force=true` ise validation bypass edilir (geç düzeltme senaryoları için).
    """
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    idem_key = get_idempotency_key(request)
    idem_lock_id: str | None = None
    if idem_key:
        claim = await claim_idempotency(
            db,
            tenant_id=tenant_id,
            scope=f"kbs:queue:{data.booking_id}:{data.guest_id or 'primary'}:{data.action}",
            idempotency_key=idem_key,
        )
        if claim["status"] == "replay":
            return claim["response"]
        if claim["status"] == "in_flight":
            raise HTTPException(409, "Aynı Idempotency-Key işleniyor, bekleyin")
        idem_lock_id = claim["lock_id"]

    try:
        with tenant_context(tenant_id):
            booking, guest, snapshot = await _build_payload_snapshot(
                tenant_id, data.booking_id, data.guest_id
            )
            effective_guest_id = data.guest_id or booking.get("guest_id")
            uncertain = await db.kbs_reports.find_one({
                "tenant_id": tenant_id, "_kind": QUEUE_KIND, "booking_id": data.booking_id,
                "guest_id": effective_guest_id, "action": data.action, "delivery_uncertain": True,
            })
            if uncertain:
                raise HTTPException(409, "Önceki bildirimin sonucu belirsiz. Tekrar göndermeden önce kurum kaydını kontrol edin ve destekle uzlaştırın.")
            held = await db.kbs_reports.find_one({
                "tenant_id": tenant_id, "_kind": QUEUE_KIND, "booking_id": data.booking_id,
                "guest_id": effective_guest_id, "action": data.action,
                "last_error": {"$regex": "already_registered|[Zz]aten [Kk]ayıtlı|[Zz]aten [Kk]ayitli"},
            }, {"_id": 1})
            if held:
                raise HTTPException(409, "Kurumda aynı kimlik için açık kayıt var; önce kurum kaydı uzlaştırılmalı.")
            accepted = await db.kbs_reports.find_one({
                "tenant_id": tenant_id, "_kind": QUEUE_KIND, "booking_id": data.booking_id,
                "guest_id": effective_guest_id, "action": data.action, "status": "done", "kbs_test": {"$ne": True},
            }, {"_id": 0})
            if accepted:
                response = {"job": accepted, "created": False}
                if idem_lock_id:
                    await complete_idempotency(db, lock_id=idem_lock_id, response_body=response)
                return response
            if not data.force:
                existing = await db.kbs_reports.find_one(
                    {
                        "_kind": QUEUE_KIND,
                        "tenant_id": tenant_id,
                        "booking_id": data.booking_id,
                        "guest_id": effective_guest_id,
                        "action": data.action,
                        "status": {"$in": ["pending", "in_progress"]},
                    },
                    {"_id": 0},
                )
                if existing:
                    # Pending isleri guncel rezervasyon/oda/kimlik verisiyle
                    # yeniden hydrate et. Boylece daha once eksik snapshot ile
                    # backoff'a giren is, kullanici tekrar Gonder dediginde ayni
                    # bozuk payload'i kullanmaz.
                    ok, missing = validate_kbs_payload(snapshot, data.action)
                    if not ok:
                        raise HTTPException(
                            status_code=422,
                            detail={
                                "error": "kbs_payload_incomplete",
                                "missing_fields": missing,
                                "message": ("KBS bildirimi için zorunlu alanlar eksik: " + ", ".join(missing)),
                            },
                        )
                    if existing.get("status") == "pending":
                        refreshed_at = _iso(_now())
                        await db.kbs_reports.update_one(
                            {
                                "_kind": QUEUE_KIND,
                                "tenant_id": tenant_id,
                                "id": existing["id"],
                                "status": "pending",
                            },
                            {
                                "$set": {
                                    "payload": snapshot,
                                    "next_retry_at": None,
                                    "last_error": None,
                                    "updated_at": refreshed_at,
                                }
                            },
                        )
                        existing["payload"] = snapshot
                        existing["next_retry_at"] = None
                        existing["last_error"] = None
                        existing["updated_at"] = refreshed_at
                    response = {"job": existing, "created": False}
                    if idem_lock_id:
                        await complete_idempotency(
                            db,
                            lock_id=idem_lock_id,
                            response_body=response,
                        )
                    return response

            # Madde 7: enqueue zamanında payload tamlığı kontrolü.
            # force=true → bypass (eksik bilgiyle bilinçli kuyruğa atma).
            if not data.force:
                ok, missing = validate_kbs_payload(snapshot, data.action)
                if not ok:
                    raise HTTPException(
                        status_code=422,
                        detail={
                            "error": "kbs_payload_incomplete",
                            "missing_fields": missing,
                            "message": ("KBS bildirimi için zorunlu alanlar eksik: " + ", ".join(missing)),
                        },
                    )

            now = _now()
            job = {
                "_kind": QUEUE_KIND,
                "id": _uuid(),
                "tenant_id": tenant_id,
                "booking_id": data.booking_id,
                "guest_id": effective_guest_id,
                "action": data.action,
                "status": "pending",
                # Atomik tekillik kilidi (partial unique index ile birlikte):
                # open jobs (pending/in_progress) için set; closed (done/dead)
                # geçişlerinde unset edilir → aynı booking+action için aynı anda
                # en fazla 1 açık iş garanti.
                "_open_lock": f"{tenant_id}:{data.booking_id}:{effective_guest_id or 'primary'}:{data.action}",
                "attempts": 0,
                "max_attempts": data.max_attempts,
                "worker_id": None,
                "leased_until": None,
                "next_retry_at": None,
                "last_error": None,
                "kbs_reference": None,
                "payload": snapshot,
                "notes": data.notes,
                "enqueued_by": current_user.email,
                "source": "manual",
                "created_at": _iso(now),
                "updated_at": _iso(now),
                "claimed_at": None,
                "completed_at": None,
                "failed_at": None,
            }
            try:
                await db.kbs_reports.insert_one(job)
            except Exception as ins_err:
                # Race: eşzamanlı başka enqueue açık iş yarattı → idempotent dön
                if "duplicate key" in str(ins_err).lower() or "E11000" in str(ins_err):
                    existing2 = await db.kbs_reports.find_one(
                        {
                            "_kind": QUEUE_KIND,
                            "tenant_id": tenant_id,
                            "_open_lock": f"{tenant_id}:{data.booking_id}:{effective_guest_id or 'primary'}:{data.action}",
                        },
                        {"_id": 0},
                    )
                    # Edge case: rakip transaction _open_lock'u unset etmiş olabilir
                    # (çok hızlı complete/dead). Ek olarak (booking, action, open) ile ara.
                    if not existing2:
                        existing2 = await db.kbs_reports.find_one(
                            {
                                "_kind": QUEUE_KIND,
                                "tenant_id": tenant_id,
                                "booking_id": data.booking_id,
                                "guest_id": effective_guest_id,
                                "action": data.action,
                                "status": {"$in": ["pending", "in_progress"]},
                            },
                            {"_id": 0},
                        )
                    if existing2:
                        response = {"job": existing2, "created": False}
                        if idem_lock_id:
                            await complete_idempotency(
                                db,
                                lock_id=idem_lock_id,
                                response_body=response,
                            )
                        return response
                raise
            job.pop("_id", None)
        response = {"job": job, "created": True}
        if idem_lock_id:
            await complete_idempotency(
                db,
                lock_id=idem_lock_id,
                response_body=response,
            )
        # SSE fan-out: tell every connected agent (this worker AND
        # other workers via Redis) that a new job is ready to claim.
        # Best-effort — a publish failure must never poison the
        # successful enqueue response.
        try:
            await kbs_queue_pubsub.publish(
                "job.available",
                tenant_id,
                job_id=job["id"],
                booking_id=job["booking_id"],
                action=job["action"],
            )
        except Exception as _pub_err:  # pragma: no cover — defensive
            logger.warning(f"KBS SSE publish (enqueue) error: {_pub_err}")
        return response
    except HTTPException:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id)
        raise
    except Exception as e:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id, error=str(e))
        raise


# --- 2) List + stats ----------------------------------------


@router.get("/queue")
async def kbs_queue_list(
    status: str | None = Query(None, description="Virgülle ayrılmış: pending,in_progress,done,failed,dead"),
    booking_id: str | None = Query(None),
    date_from: str | None = Query(None, description="created_at >= ISO date"),
    date_to: str | None = Query(None, description="created_at <= ISO date"),
    limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),
):
    """Kuyruk listesi + tüm statüler için sayım (status bar için)."""
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    q: dict = {"_kind": QUEUE_KIND, "tenant_id": tenant_id}
    wanted_statuses: list[str] = []
    if status:
        wanted_statuses = [s.strip() for s in status.split(",") if s.strip()]
        bad = [s for s in wanted_statuses if s not in QUEUE_STATUSES]
        if bad:
            raise HTTPException(400, f"Geçersiz status: {bad}")
    if booking_id:
        q["booking_id"] = booking_id
    if date_from or date_to:
        q["created_at"] = {}
        if date_from:
            q["created_at"]["$gte"] = date_from
        if date_to:
            q["created_at"]["$lte"] = date_to + "T23:59:59"

    # Madde 3: stuck-worker recovery — pending isteyen ajan, lease süresi
    # dolmuş in_progress işleri de görsün (claim endpoint zaten kabul ediyor).
    #
    # Madde 5 (Faz 5 / SSE coherence): "pending" listing must hide
    # retry-deferred jobs whose ``next_retry_at`` is still in the
    # future — otherwise an agent reconnecting and reconciling via
    # ``GET /queue?status=pending`` would call ``POST /claim`` on
    # them, get HTTP 409 (claim CAS already filters
    # ``next_retry_at <= now``), and tight-loop. We mirror the claim
    # endpoint's filter here so list <-> claim stay coherent and the
    # SSE contract's promise ("retry not visible until back-off
    # elapses") is actually true.
    now_iso_view = _iso(_now())
    if wanted_statuses == ["pending"]:
        pending_claimable = {
            "status": "pending",
            "$or": [
                {"next_retry_at": None},
                {"next_retry_at": {"$exists": False}},
                {"next_retry_at": {"$lte": now_iso_view}},
            ],
        }
        in_progress_stuck = {
            "status": "in_progress",
            "leased_until": {"$lt": now_iso_view},
        }
        q["$or"] = [pending_claimable, in_progress_stuck]
    elif wanted_statuses:
        q["status"] = {"$in": wanted_statuses}

    with tenant_context(tenant_id):
        jobs = await db.kbs_reports.find(q, {"_id": 0}).sort("created_at", -1).to_list(limit)

        # Durable production receipts are authoritative for each action.
        # Obsolete pending/failed/dead copies must not reappear after refresh.
        delivery_booking_ids = list({job.get("booking_id") for job in jobs if job.get("booking_id")})
        delivered_checkins: set[str] = set()
        delivered_checkouts: set[str] = set()
        if delivery_booking_ids:
            async for booking in db.bookings.find(
                {
                    "tenant_id": tenant_id,
                    "id": {"$in": delivery_booking_ids},
                },
                {
                    "_id": 0,
                    "id": 1,
                    "kbs_reported": 1,
                    "kbs_test": 1,
                    "kbs_checkout_reported": 1,
                    "kbs_checkout_test": 1,
                },
            ):
                booking_key = str(booking.get("id") or "")
                if booking.get("kbs_reported") and not booking.get("kbs_test"):
                    delivered_checkins.add(booking_key)
                if booking.get("kbs_checkout_reported") and not booking.get("kbs_checkout_test"):
                    delivered_checkouts.add(booking_key)
        jobs = [
            job
            for job in jobs
            if not (
                ((job.get("action") or "checkin") == "checkin" and str(job.get("booking_id") or "") in delivered_checkins)
                or (job.get("action") == "checkout" and str(job.get("booking_id") or "") in delivered_checkouts)
            )
        ]

        # Tüm statüler için sayım (status bar)
        pipeline = [
            {"$match": {"_kind": QUEUE_KIND, "tenant_id": tenant_id}},
            {
                "$lookup": {
                    "from": "bookings",
                    "let": {
                        "booking_id": "$booking_id",
                        "job_tenant_id": "$tenant_id",
                    },
                    "pipeline": [
                        {
                            "$match": {
                                "$expr": {
                                    "$and": [
                                        {"$eq": ["$id", "$$booking_id"]},
                                        {"$eq": ["$tenant_id", "$$job_tenant_id"]},
                                    ]
                                }
                            }
                        },
                        {
                            "$project": {
                                "_id": 0,
                                "kbs_reported": 1,
                                "kbs_test": 1,
                                "kbs_checkout_reported": 1,
                                "kbs_checkout_test": 1,
                            }
                        },
                    ],
                    "as": "delivery_booking",
                }
            },
            {"$set": {"delivery_booking": {"$arrayElemAt": ["$delivery_booking", 0]}}},
            {
                "$match": {
                    "$expr": {
                        "$not": [
                            {
                                "$or": [
                                    {
                                        "$and": [
                                            {
                                                "$eq": [
                                                    {"$ifNull": ["$action", "checkin"]},
                                                    "checkin",
                                                ]
                                            },
                                            {"$eq": ["$delivery_booking.kbs_reported", True]},
                                            {"$ne": ["$delivery_booking.kbs_test", True]},
                                        ]
                                    },
                                    {
                                        "$and": [
                                            {"$eq": ["$action", "checkout"]},
                                            {
                                                "$eq": [
                                                    "$delivery_booking.kbs_checkout_reported",
                                                    True,
                                                ]
                                            },
                                            {
                                                "$ne": [
                                                    "$delivery_booking.kbs_checkout_test",
                                                    True,
                                                ]
                                            },
                                        ]
                                    },
                                ]
                            }
                        ]
                    }
                }
            },
            {"$group": {"_id": "$status", "count": {"$sum": 1}}},
        ]
        stats = dict.fromkeys(QUEUE_STATUSES, 0)
        async for row in db.kbs_reports.aggregate(pipeline):
            if row["_id"] in stats:
                stats[row["_id"]] = row["count"]

    return {
        "jobs": jobs,
        "total": len(jobs),
        "stats": stats,
    }


@router.delete("/queue")
async def kbs_queue_clear(
    confirm: str = Query(..., description="KBS_KUYRUGUNU_TEMIZLE"),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_settings")),
):
    """Otelin işlem kuyruğunu sıfırlar; resmi gönderim geçmişini korur."""
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")
    if confirm != "KBS_KUYRUGUNU_TEMIZLE":
        raise HTTPException(400, "KBS kuyruğunu temizlemek için onay metni geçersiz")

    queue_filter = {"_kind": QUEUE_KIND, "tenant_id": tenant_id, "delivery_uncertain": {"$ne": True}, "status": {"$ne": "in_progress"}}
    with tenant_context(tenant_id):
        status_rows = await db.kbs_reports.aggregate(
            [
                {"$match": queue_filter},
                {"$group": {"_id": "$status", "count": {"$sum": 1}}},
            ]
        ).to_list(None)
        result = await db.kbs_reports.delete_many(queue_filter)

    removed_by_status = {str(row.get("_id") or "unknown"): row.get("count", 0) for row in status_rows}
    await log_audit_event(
        tenant_id=tenant_id,
        user_id=str(getattr(current_user, "id", None) or getattr(current_user, "email", "unknown")),
        action="kbs.queue.clear",
        entity_type="kbs_queue",
        entity_id=tenant_id,
        details=f"KBS işlem kuyruğu sıfırlandı: {result.deleted_count} kayıt silindi; resmi bildirim geçmişi korundu.",
        before_value={"count": result.deleted_count, "by_status": removed_by_status},
        after_value={"count": 0},
        db=db,
        severity="warning",
    )
    return {
        "deleted_count": result.deleted_count,
        "deleted_by_status": removed_by_status,
        "official_history_preserved": True,
    }


# --- 3) Atomic claim with lease -----------------------------


class KBSQueueClaim(BaseModel):
    worker_id: str = Field(..., min_length=1, max_length=120)
    lease_seconds: int = Field(DEFAULT_LEASE_SECONDS, ge=30, le=3600)


@router.post("/queue/{job_id}/claim")
async def kbs_queue_claim(
    job_id: str,
    data: KBSQueueClaim,
    current_user: User = Depends(get_kbs_worker_user),
    _perm=Depends(require_op("view_reports")),
):
    """Atomik claim: pending → in_progress (worker_id + lease).

    Stuck-worker kurtarma: in_progress AND leased_until < now ise yeniden
    claim edilebilir. Aksi halde 409 döner (başkası işliyor).
    Her başarılı claim'de attempts +1.
    """
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    from core.kbs_cloud import config_query

    if await db.kbs_cloud_configs.find_one(config_query(tenant_id), {"_id": 1}):
        raise HTTPException(409, "Bu tesisin bildirimleri sunucu göndericisi tarafından yönetiliyor; tarayıcıdan gönderilemez.")

    now = _now()
    leased_until = now + timedelta(seconds=data.lease_seconds)
    stale = await db.kbs_reports.find_one({"_kind": QUEUE_KIND, "tenant_id": tenant_id,
        "id": job_id, "status": "in_progress", "leased_until": {"$lt": _iso(now)}}, {"_id": 0})
    if stale and not _kbs_test_mode():
        from core.kbs_cloud import _hold_delivery
        await _hold_delivery(db, stale, "delivery_unknown_check_authority", uncertain=True, transport="browser_extension")
        raise HTTPException(409, "Teslim sonucu belirsiz; kurum kaydı uzlaştırılmadan tekrar gönderilemez.")

    # Atomik: ya pending (backoff penceresi geçmiş) ya da lease'i süren in_progress
    now_iso = _iso(now)
    query = {
        "_kind": QUEUE_KIND,
        "tenant_id": tenant_id,
        "id": job_id,
        "$or": [
            # Server-side backoff zorlaması: pending iş ancak retry penceresi
            # geçtiyse claim edilebilir (next_retry_at boş ya da geçmişte)
            {
                "$and": [
                    {"status": "pending"},
                    {
                        "$or": [
                            {"next_retry_at": None},
                            {"next_retry_at": {"$exists": False}},
                            {"next_retry_at": {"$lte": now_iso}},
                        ]
                    },
                ]
            },
            # Stuck-worker kurtarma: lease süresi dolmuş in_progress
            {"status": "in_progress", "leased_until": {"$lt": now_iso}},
        ],
    }
    update = {
        "$set": {
            "status": "in_progress",
            "worker_id": data.worker_id,
            "leased_until": _iso(leased_until),
            "claimed_at": _iso(now),
            "updated_at": _iso(now),
        },
        "$inc": {"attempts": 1},
    }

    with tenant_context(tenant_id):
        # Her claim'de snapshot'i yeniden kur: bekleme/backoff sirasinda oda
        # degismis veya eski bir is oda numarasi olmadan olusmus olabilir.
        claimable = await db.kbs_reports.find_one(
            query,
            {"_id": 0, "booking_id": 1, "guest_id": 1, "action": 1},
        )
        if claimable:
            from core.kbs_readiness import checkin_confirmed

            if claimable.get('action') == 'checkout' and not _kbs_test_mode() and not await checkin_confirmed(db, {**claimable, 'tenant_id': tenant_id}):
                raise HTTPException(409, 'awaiting_checkin_confirmation')
            _booking, _guest, fresh_snapshot = await _build_payload_snapshot(
                tenant_id,
                claimable["booking_id"],
                claimable.get("guest_id"),
            )
            ok, missing = validate_kbs_payload(
                fresh_snapshot,
                claimable.get("action") or "checkin",
            )
            if not ok:
                validation_error = "kbs_payload_incomplete: " + ", ".join(missing)
                dead_result = await db.kbs_reports.update_one(
                    query,
                    {
                        "$set": {
                            "status": "dead",
                            "worker_id": None,
                            "leased_until": None,
                            "next_retry_at": None,
                            "failed_at": _iso(now),
                            "updated_at": _iso(now),
                            "last_error": validation_error,
                            "payload": fresh_snapshot,
                        },
                        "$unset": {"_open_lock": ""},
                    },
                )
                if dead_result.modified_count:
                    raise HTTPException(
                        status_code=422,
                        detail={
                            "error": "kbs_payload_incomplete",
                            "missing_fields": missing,
                            "message": ("KBS bildirimi için zorunlu alanlar eksik: " + ", ".join(missing)),
                        },
                    )
            update["$set"]["payload"] = fresh_snapshot

        # find_one_and_update'da return_document=AFTER yok ise sonuç eski hâl olabilir;
        # motor 3.x sürümünde ReturnDocument.AFTER lazım. Burada güvenli yol: update,
        # sonra fresh fetch.
        result = await db.kbs_reports.update_one(query, update)
        if result.modified_count == 0:
            existing = await db.kbs_reports.find_one(
                {"_kind": QUEUE_KIND, "tenant_id": tenant_id, "id": job_id},
                {"_id": 0},
            )
            if not existing:
                raise HTTPException(404, "İş bulunamadı")
            if existing["status"] in ("done", "dead"):
                raise HTTPException(
                    409,
                    f"İş zaten kapanmış ({existing['status']})",
                )
            # Backoff penceresinde mi?
            next_retry = existing.get("next_retry_at")
            if existing["status"] == "pending" and next_retry and next_retry > now_iso:
                raise HTTPException(
                    409,
                    f"Retry penceresi dolmadı, şu zamana kadar bekle: {next_retry}",
                )
            raise HTTPException(
                409,
                f"İş başka bir worker tarafından işleniyor: {existing.get('worker_id')}",
            )
        job = await db.kbs_reports.find_one(
            {"_kind": QUEUE_KIND, "tenant_id": tenant_id, "id": job_id},
            {"_id": 0},
        )
        # max_attempts aşıldıysa hemen dead'e çek
        if job and job.get("attempts", 0) > job.get("max_attempts", DEFAULT_MAX_ATTEMPTS):
            await db.kbs_reports.update_one(
                {"_kind": QUEUE_KIND, "tenant_id": tenant_id, "id": job_id},
                {
                    "$set": {
                        "status": "dead",
                        "failed_at": _iso(now),
                        "updated_at": _iso(now),
                        "last_error": "max_attempts exceeded on claim",
                    },
                    # Closed state: _open_lock'u kaldır → yeni iş açılabilsin
                    "$unset": {"_open_lock": ""},
                },
            )
            # Madde 6: dead-letter alarm
            await _raise_kbs_alert(
                tenant_id,
                kind="dead_letter",
                job=job,
                error="max_attempts exceeded on claim",
            )
            raise HTTPException(409, "Maks. deneme sayısı aşıldı (dead)")

    # A cloud takeover may have happened after the initial ownership check.
    # Release before returning any payload to an external/browser sender.
    if job and await db.kbs_cloud_configs.find_one(config_query(tenant_id), {"_id": 1}):
        await db.kbs_reports.update_one(
            {"tenant_id": tenant_id, "id": job_id, "status": "in_progress", "worker_id": data.worker_id},
            {"$set": {"status": "pending", "worker_id": None, "leased_until": None}, "$inc": {"attempts": -1}},
        )
        raise HTTPException(409, "Gönderici sunucuya taşındı; tarayıcı işi serbest bıraktı.")
    return {"job": job}


# --- 4) Complete --------------------------------------------


class KBSQueueComplete(BaseModel):
    worker_id: str = Field(..., min_length=1)
    kbs_reference: str = Field(..., min_length=1, max_length=200)
    authority: str | None = Field(None, pattern="^(polis|jandarma)$")
    official_reference: bool | None = None
    authority_response_code: str = Field("", max_length=100)
    authority_response_message: str = Field("", max_length=500)
    notes: str = ""


async def _reject_external_cloud_worker(tenant_id: str) -> None:
    from core.kbs_cloud import config_query

    if await db.kbs_cloud_configs.find_one(config_query(tenant_id), {"_id": 1}):
        raise HTTPException(409, "Sunucu gönderiminin sonucu tarayıcı veya harici worker tarafından değiştirilemez.")


@router.post("/queue/{job_id}/complete")
async def kbs_queue_complete(
    job_id: str,
    data: KBSQueueComplete,
    request: Request,
    current_user: User = Depends(get_kbs_worker_user),
    _perm=Depends(require_op("view_reports")),
):
    """Worker başarıyla bildirdi: in_progress → done.

    Sadece claim'i alan worker tamamlayabilir (worker_id eşleşmeli).
    Side-effect: action'a özel kalıcı teslimat alanları booking'e yazılır;
    legacy uyumluluk için kbs_reports'a tek-misafir özet kaydı eklenir.

    Header `Idempotency-Key` ile aynı çağrı retry edilebilir (replay).
    `KBS_TEST_MODE=1` env iken kbs_reference "TEST-" prefix'i şart;
    booking üzerinde `kbs_test=true` işareti tutulur.
    """
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    # Madde 8: test mode — TEST- prefix zorunlu, prod referans kaçışını engeller.
    test_mode = _kbs_test_mode()
    is_test_ref = data.kbs_reference.startswith("TEST-")
    if is_test_ref and not test_mode:
        raise HTTPException(
            422,
            "TEST referansı production KBS teslimatı olarak kabul edilemez",
        )
    if test_mode and not is_test_ref:
        raise HTTPException(
            422,
            "KBS_TEST_MODE açık iken kbs_reference 'TEST-' ile başlamalı",
        )

    await _reject_external_cloud_worker(tenant_id)
    idem_key = get_idempotency_key(request)
    idem_lock_id: str | None = None
    if idem_key:
        claim = await claim_idempotency(
            db,
            tenant_id=tenant_id,
            scope=f"kbs:complete:{job_id}",
            idempotency_key=idem_key,
        )
        if claim["status"] == "replay":
            return claim["response"]
        if claim["status"] == "in_flight":
            raise HTTPException(409, "Aynı Idempotency-Key işleniyor, bekleyin")
        idem_lock_id = claim["lock_id"]

    try:
        now = _now()
        with tenant_context(tenant_id):
            job = await db.kbs_reports.find_one(
                {"_kind": QUEUE_KIND, "tenant_id": tenant_id, "id": job_id},
                {"_id": 0},
            )
            if not job:
                raise HTTPException(404, "İş bulunamadı")
            if job["status"] != "in_progress":
                raise HTTPException(
                    409,
                    f"Sadece in_progress işler tamamlanabilir (mevcut: {job['status']})",
                )
            if job.get("worker_id") != data.worker_id:
                raise HTTPException(
                    403,
                    f"Bu işi farklı worker claim etmiş: {job.get('worker_id')}",
                )

            # CAS: yalnızca hâlâ aynı worker'ın in_progress'i ise geçir.
            # Çift complete çağrısında ya da worker arada değiştiyse side-effect tetiklenmez.
            cas_result = await db.kbs_reports.update_one(
                {
                    "_kind": QUEUE_KIND,
                    "tenant_id": tenant_id,
                    "id": job_id,
                    "status": "in_progress",
                    "worker_id": data.worker_id,
                },
                {
                    "$set": {
                        "status": "done",
                        "kbs_reference": data.kbs_reference,
                        "completed_at": _iso(now),
                        "updated_at": _iso(now),
                        "kbs_test": is_test_ref,
                        "authority": data.authority,
                        "official_reference": data.official_reference,
                        "authority_response_code": data.authority_response_code,
                        "authority_response_message": data.authority_response_message,
                        "notes": (job.get("notes") or "") + (("\n" + data.notes) if data.notes else ""),
                    },
                    # Closed state: _open_lock'u kaldır → aynı booking+action için
                    # tekrar enqueue açılabilsin (örn. checkout sonrası farklı action).
                    "$unset": {"_open_lock": ""},
                },
            )
            if cas_result.modified_count == 0:
                # İş aralıkta değişti (lease expired + başka worker claim etti vs.)
                raise HTTPException(
                    409,
                    "İş aralıkta değişti, complete uygulanamadı (lease expired olabilir)",
                )
            # Check-in and check-out are independent legal notifications.
            # Never overwrite the check-in receipt when checkout completes.
            action = job.get("action") or "checkin"
            if action == "checkout":
                booking_update = {
                    "kbs_checkout_reported": True,
                    "kbs_checkout_reported_at": _iso(now),
                    "kbs_checkout_status": "sent",
                    "kbs_checkout_sent_at": _iso(now),
                    "kbs_checkout_reference": data.kbs_reference,
                    "kbs_checkout_test": is_test_ref,
                    "kbs_checkout_authority": data.authority,
                    "kbs_checkout_reference_official": data.official_reference,
                    "kbs_checkout_response_code": data.authority_response_code,
                    "kbs_checkout_response_message": data.authority_response_message,
                }
            else:
                booking_update = {
                    "kbs_reported": True,
                    "kbs_reported_at": _iso(now),
                    "kbs_status": "sent",
                    "kbs_sent_at": _iso(now),
                    "kbs_reference": data.kbs_reference,
                    "kbs_test": is_test_ref,
                    "kbs_authority": data.authority,
                    "kbs_reference_official": data.official_reference,
                    "kbs_response_code": data.authority_response_code,
                    "kbs_response_message": data.authority_response_message,
                }
            booking_query = {"tenant_id": tenant_id, "id": job["booking_id"]}
            if job.get("guest_id"):
                booking_query["guest_id"] = job["guest_id"]
            await db.bookings.update_one(booking_query, {"$set": booking_update})
            # Legacy uyumluluk: kbs_reports'a özet ekle (_kind=report)
            report_id = _uuid()
            await db.kbs_reports.insert_one(
                {
                    "_kind": REPORT_KIND,
                    "id": report_id,
                    "tenant_id": tenant_id,
                    "date": (job["payload"].get("check_in") or _iso(now))[:10],
                    "status": "submitted",
                    "guest_count": 1,
                    "guest_ids": [job["booking_id"]],
                    "booking_id": job["booking_id"],
                    "action": action,
                    "submission_reference": data.kbs_reference,
                    "authority": data.authority,
                    "official_reference": data.official_reference,
                    "authority_response_code": data.authority_response_code,
                    "authority_response_message": data.authority_response_message,
                    "notes": data.notes or "via queue",
                    "submitted_by": f"worker:{data.worker_id}",
                    "submitted_by_email": current_user.email,
                    "queue_job_id": job_id,
                    "kbs_test": is_test_ref,
                    "created_at": _iso(now),
                }
            )

            job = await db.kbs_reports.find_one(
                {"_kind": QUEUE_KIND, "tenant_id": tenant_id, "id": job_id},
                {"_id": 0},
            )
        response = {"job": job, "report_id": report_id, "test_mode": test_mode}
        if idem_lock_id:
            await complete_idempotency(
                db,
                lock_id=idem_lock_id,
                response_body=response,
            )
        # SSE fan-out: notify other connected agents that this job is
        # closed so a stale UI can stop showing it. Best-effort.
        try:
            await kbs_queue_pubsub.publish(
                "job.completed",
                tenant_id,
                job_id=job_id,
                booking_id=job.get("booking_id", ""),
                action=job.get("action", ""),
            )
        except Exception as _pub_err:  # pragma: no cover — defensive
            logger.warning(f"KBS SSE publish (complete) error: {_pub_err}")
        return response
    except HTTPException:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id)
        raise
    except Exception as e:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id, error=str(e))
        raise


# --- 5) Fail (with retry / dead) ----------------------------


class KBSQueueFail(BaseModel):
    worker_id: str = Field(..., min_length=1)
    error: str = Field(..., min_length=1, max_length=2000)
    retry: bool = True
    delivery_uncertain: bool = False


@router.post("/queue/{job_id}/fail")
async def kbs_queue_fail(
    job_id: str,
    data: KBSQueueFail,
    request: Request,
    current_user: User = Depends(get_kbs_worker_user),
    _perm=Depends(require_op("view_reports")),
):
    """Worker hata bildirdi.

    retry=True ve attempts < max_attempts → status=pending,
      next_retry_at = now + exp.backoff(attempts), worker/lease temizlenir.
    Aksi halde → status=dead, failed_at set edilir + dead-letter alarmı.

    Header `Idempotency-Key` ile aynı çağrı retry edilebilir (replay).
    """
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    await _reject_external_cloud_worker(tenant_id)
    idem_key = get_idempotency_key(request)
    idem_lock_id: str | None = None
    if idem_key:
        claim = await claim_idempotency(
            db,
            tenant_id=tenant_id,
            scope=f"kbs:fail:{job_id}",
            idempotency_key=idem_key,
        )
        if claim["status"] == "replay":
            return claim["response"]
        if claim["status"] == "in_flight":
            raise HTTPException(409, "Aynı Idempotency-Key işleniyor, bekleyin")
        idem_lock_id = claim["lock_id"]

    try:
        now = _now()
        with tenant_context(tenant_id):
            job = await db.kbs_reports.find_one(
                {"_kind": QUEUE_KIND, "tenant_id": tenant_id, "id": job_id},
                {"_id": 0},
            )
            if not job:
                raise HTTPException(404, "İş bulunamadı")
            if job["status"] != "in_progress":
                raise HTTPException(
                    409,
                    f"Sadece in_progress iş fail edilebilir (mevcut: {job['status']})",
                )
            if job.get("worker_id") != data.worker_id:
                raise HTTPException(
                    403,
                    f"Bu işi farklı worker claim etmiş: {job.get('worker_id')}",
                )

            attempts = job.get("attempts", 0)
            max_attempts = job.get("max_attempts", DEFAULT_MAX_ATTEMPTS)
            permanent_error = _is_permanent_kbs_error(data.error)
            uncertain = data.delivery_uncertain or data.error == "delivery_unknown_check_authority"
            will_retry = data.retry and not permanent_error and not uncertain and attempts < max_attempts
            next_retry_at = None

            if will_retry:
                next_retry_at = _iso(now + timedelta(seconds=_backoff_seconds(attempts)))
                update = {
                    "status": "pending",
                    "worker_id": None,
                    "leased_until": None,
                    "next_retry_at": next_retry_at,
                    "last_error": data.error,
                    "updated_at": _iso(now),
                }
            else:
                update = {
                    "status": "dead",
                    "failed_at": _iso(now),
                    "last_error": data.error,
                    "updated_at": _iso(now),
                }

            # CAS: idempotent. İş aralıkta başka bir transition geçirdiyse no-op
            update_op: dict = {"$set": update}
            if uncertain:
                update_op["$set"].update({"delivery_uncertain": True, "last_error": "delivery_unknown_check_authority"})
            # Closed state (dead): _open_lock'u kaldır → yeni iş açılabilsin
            from core.kbs_operational_view import delivery_reason
            if not will_retry and not uncertain and delivery_reason({"last_error": data.error}, []) != "already_registered":
                update_op["$unset"] = {"_open_lock": ""}
            cas_result = await db.kbs_reports.update_one(
                {
                    "_kind": QUEUE_KIND,
                    "tenant_id": tenant_id,
                    "id": job_id,
                    "status": "in_progress",
                    "worker_id": data.worker_id,
                },
                update_op,
            )
            if cas_result.modified_count == 0:
                raise HTTPException(
                    409,
                    "İş aralıkta değişti, fail uygulanamadı (lease expired olabilir)",
                )
            job = await db.kbs_reports.find_one(
                {"_kind": QUEUE_KIND, "tenant_id": tenant_id, "id": job_id},
                {"_id": 0},
            )

        # Madde 6: dead-letter alarmı (transaction sonrası)
        if not will_retry and job and job.get("status") == "dead":
            await _raise_kbs_alert(
                tenant_id,
                kind="dead_letter",
                job=job,
                error=data.error,
            )

        response = {
            "job": job,
            "will_retry": will_retry,
            "next_retry_at": next_retry_at,
            "permanent_error": permanent_error,
        }
        if idem_lock_id:
            await complete_idempotency(
                db,
                lock_id=idem_lock_id,
                response_body=response,
            )
        # SSE fan-out:
        #   will_retry=True  → ``job.retry_scheduled`` *now*. The job
        #     IS NOT immediately claimable: ``GET /queue?status=pending``
        #     and ``POST /claim`` filter on ``next_retry_at <= now``,
        #     so emitting ``job.available`` here would just spam 409s.
        #     The agent uses ``next_retry_at`` to schedule a delayed
        #     reconcile/claim instead of reacting instantly.
        #   will_retry=False → ``job.failed`` (terminal) so UIs can
        #     remove it from the active list and surface the error.
        try:
            if will_retry:
                await kbs_queue_pubsub.publish(
                    "job.retry_scheduled",
                    tenant_id,
                    job_id=job_id,
                    booking_id=(job or {}).get("booking_id", ""),
                    action=(job or {}).get("action", ""),
                    extra={
                        "next_retry_at": next_retry_at,
                        "attempts": (job or {}).get("attempts", 0),
                        "max_attempts": (job or {}).get("max_attempts", DEFAULT_MAX_ATTEMPTS),
                    },
                )
            else:
                await kbs_queue_pubsub.publish(
                    "job.failed",
                    tenant_id,
                    job_id=job_id,
                    booking_id=(job or {}).get("booking_id", ""),
                    action=(job or {}).get("action", ""),
                )
        except Exception as _pub_err:  # pragma: no cover — defensive
            logger.warning(f"KBS SSE publish (fail) error: {_pub_err}")
        return response
    except HTTPException:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id)
        raise
    except Exception as e:
        if idem_lock_id:
            await release_idempotency(db, lock_id=idem_lock_id, error=str(e))
        raise


# ============================================================
# Faz 3.5 — Server-Sent Events (push notification stream)
# ============================================================

# Heartbeat cadence — must be shorter than common idle-timeout values
# of intermediary proxies / load balancers (typically 60 s on cloud
# providers). 25 s gives a comfortable margin and also acts as the
# probe that detects half-closed sockets so the server-side asyncio
# task can clean up its subscriber slot.
_SSE_HEARTBEAT_SECONDS = 25.0


@router.post("/queue/{job_id}/requeue")
async def kbs_queue_requeue(
    job_id: str,
    reason: str = "manual_resend",
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),
):
    """Tamamlanmış (done) veya başarısız (failed/dead) bir işi tekrar 'pending'
    durumuna alır. Jandarma SOAP gibi resmi referans dönmeyen entegrasyonlarda
    'Gönderildi' görünmesine rağmen KBS'ye ulaşmayan bildirimleri tekrar göndermek için.

    Yalnızca done / failed / dead statüsündeki işler requeue edilebilir.
    in_progress işler dokunulmadan bırakılır (başka worker işliyor olabilir).
    """
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    with tenant_context(tenant_id):
        job = await db.kbs_reports.find_one(
            {"_kind": QUEUE_KIND, "tenant_id": tenant_id, "id": job_id},
            {"_id": 0},
        )
        if not job:
            raise HTTPException(404, "İş bulunamadı")

        if job.get("delivery_uncertain"):
            raise HTTPException(409, "Teslim sonucu belirsiz; kurum kaydı uzlaştırılmadan tekrar gönderilemez.")
        from core.kbs_operational_view import delivery_reason
        if delivery_reason(job, []) == 'already_registered':
            raise HTTPException(409, 'Kurumda açık kimlik kaydı var; uzlaştırılmadan tekrar gönderilemez.')
        if job["status"] not in ("failed", "dead"):
            raise HTTPException(
                409,
                "Yalnız reddedilmiş işler tekrar denenebilir; kabul edilmiş bildirim yeniden gönderilemez.",
            )
        concurrent = await db.kbs_reports.find_one({
            "_kind": QUEUE_KIND, "tenant_id": tenant_id, "booking_id": job["booking_id"],
            "guest_id": job.get("guest_id"), "action": job.get("action"), "id": {"$ne": job_id},
            "$or": [{"status": {"$in": ["pending", "in_progress"]}}, {"status": "done", "kbs_test": {"$ne": True}},
                    {"delivery_uncertain": True}, {"last_error": "already_registered"}],
        }, {"_id": 1})
        if concurrent:
            raise HTTPException(409, "Aynı kişi için başka açık veya teslim edilmiş bildirim var; önce durumunu kontrol edin.")

        now = _now()
        from pymongo.errors import DuplicateKeyError
        try:
            updated_result = await db.kbs_reports.update_one(
                {"_kind": QUEUE_KIND, "tenant_id": tenant_id, "id": job_id, "status": job["status"], "delivery_uncertain": {"$ne": True}},
                {
                    "$set": {
                        "status": "pending",
                        "worker_id": None,
                        "claimed_at": None,
                        "completed_at": None,
                        "failed_at": None,
                        "kbs_reference": None,
                        "last_error": None,
                        "next_retry_at": None,
                        "updated_at": _iso(now),
                        "_open_lock": f"{tenant_id}:{job['booking_id']}:{job.get('guest_id') or 'primary'}:{job.get('action')}",
                        "notes": (job.get("notes") or "") + f"\n[{_iso(now)}] Tekrar kuyruğa alındı ({reason}) — {current_user.name}",
                    },
                },
            )
        except DuplicateKeyError:
            raise HTTPException(409, 'Aynı kişi için başka bildirim zaten hazırlanıyor; listeyi yenileyin.') from None
        if not updated_result.matched_count:
            raise HTTPException(409, 'Bildirim durumu değişti; tekrar kontrol edin.')

        updated = await db.kbs_reports.find_one(
            {"_kind": QUEUE_KIND, "tenant_id": tenant_id, "id": job_id},
            {"_id": 0},
        )

    # SSE fan-out: bağlı eklentilere yeni iş var sinyali
    try:
        await kbs_queue_pubsub.publish(
            "job.requeued",
            tenant_id,
            job_id=job_id,
            booking_id=job.get("booking_id", ""),
            action=job.get("action", ""),
        )
    except Exception:  # noqa: BLE001
        pass

    return {"ok": True, "job": updated}


# Maximum stream lifetime. Forces a clean reconnect every ~6 hours
# even on perfectly healthy connections so long-running agents
# refresh JWTs and re-establish a known-good state.
_SSE_MAX_STREAM_SECONDS = 6 * 60 * 60


@router.get("/queue/stream")
async def kbs_queue_stream(
    request: Request,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),
):
    """Server-Sent Events stream of KBS queue lifecycle events for the
    caller's tenant. Designed for the desktop KBS agent app to replace
    polling ``GET /queue`` with push-based notifications.

    Auth: Bearer JWT (same as every other ``/api/kbs/*`` endpoint).
    The agent reuses the operator's session token; no separate API key
    is required. ``tenant_id`` is derived from the token, not from a
    query parameter — so the stream is automatically scoped to one
    hotel and cannot be tricked into receiving another tenant's
    events.

    Events:
      - ``ready``               sent once on connect with ``{"instance":...}``.
      - ``job.available``       a fresh enqueue — claim immediately.
      - ``job.retry_scheduled`` a previously-failed job will be
                                claimable at ``next_retry_at`` (in
                                payload). Schedule a delayed claim;
                                do NOT race to claim now (server
                                blocks until the back-off elapses).
      - ``job.completed``       another worker reported success.
      - ``job.failed``          job moved to terminal ``dead`` state.
      - ``heartbeat``           every 25 s, ``data: {"ts":"..."}``. The
                                client may use this as a liveness probe;
                                absence of a heartbeat for >60 s is a
                                strong signal the connection is broken
                                and the client should reconnect.

    Reconnect: SSE is a one-way HTTP stream over a long-lived response.
    On disconnect (network blip, reverse proxy timeout, the 6 h
    server-side rotation) the client reconnects via standard
    EventSource semantics; missed events should be reconciled with a
    single ``GET /queue?status=pending`` call after each reconnect
    (this endpoint is intentionally fire-and-forget — no on-disk
    backlog or Last-Event-ID replay).

    Multi-worker correctness: events published on any worker reach
    every connected agent through the Redis pub/sub bridge in
    ``infra.kbs_queue_pubsub``.
    """
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    # Register *before* the generator starts so we can't miss an event
    # that arrives between the HTTP handshake and the first ``await``.
    queue = await kbs_queue_pubsub.add_subscriber(tenant_id)
    started_at = datetime.now(UTC)

    async def event_generator():
        try:
            # Initial ``ready`` frame so the client knows the stream
            # is live (without waiting up to 25 s for the first
            # heartbeat). Includes the worker instance id for
            # operational debugging — it has no security value and
            # the same id is in the Redis pubsub envelope.
            metrics = kbs_queue_pubsub.get_metrics()
            ready_payload = {
                "instance": metrics.get("instance_id", ""),
                "ts": _iso(_now()),
                "heartbeat_seconds": _SSE_HEARTBEAT_SECONDS,
            }
            yield f"event: ready\ndata: {json.dumps(ready_payload)}\n\n"

            while True:
                # Disconnect / lifetime check.
                if await request.is_disconnected():
                    break
                if (datetime.now(UTC) - started_at).total_seconds() > _SSE_MAX_STREAM_SECONDS:
                    yield (f'event: server_rotate\ndata: {{"reason": "max_stream_age"}}\n\n')
                    break

                # Wait for next event or heartbeat tick — whichever
                # comes first. ``wait_for`` cancels the queue.get
                # cleanly on timeout so we never leak tasks.
                try:
                    event = await asyncio.wait_for(
                        queue.get(),
                        timeout=_SSE_HEARTBEAT_SECONDS,
                    )
                except TimeoutError:
                    yield (f"event: heartbeat\ndata: {json.dumps({'ts': _iso(_now())})}\n\n")
                    continue

                event_type = str(event.get("type") or "message")
                # Defense in depth: although the pubsub bridge is
                # already filtering by tenant_id, double-check here
                # so a future routing bug can't leak cross-tenant.
                if event.get("tenant_id") and event["tenant_id"] != tenant_id:
                    continue
                yield f"event: {event_type}\ndata: {json.dumps(event)}\n\n"
        except asyncio.CancelledError:
            # Client closed; FastAPI cancels the generator task. No
            # logging — happens on every legitimate disconnect.
            raise
        except Exception as e:
            logger.warning(f"KBS SSE generator error: {e}")
        finally:
            await kbs_queue_pubsub.remove_subscriber(tenant_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            # Disable any reverse-proxy buffering (nginx etc.) so
            # events flush immediately.
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


# ============================================================
# Faz 4 — Alarm + setup-info (madde 6 + 9)
# ============================================================


@router.get("/alerts")
async def kbs_alerts_list(
    acknowledged: bool | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),
):
    """KBS alarmları (dead_letter, missing_data, max_attempts).

    GM dashboard'da kırmızı rozet için kullanılır. acknowledged=False
    sadece aksiyon alınmamışları döner.
    """
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    q: dict = {"tenant_id": tenant_id}
    if acknowledged is not None:
        q["acknowledged"] = acknowledged

    with tenant_context(tenant_id):
        alerts = await db.kbs_alerts.find(q, {"_id": 0}).sort("created_at", -1).to_list(limit)
        unack_count = await db.kbs_alerts.count_documents(
            {"tenant_id": tenant_id, "acknowledged": False},
        )

    # KBS otomatik gönderici kimlik bilgisi sistem geneli olduğu için
    # `send_unconfigured` config alarmı tenant_id="_system" ile yazılır.
    # Bunu yalnızca platform yöneticisi (super_admin) görür; tenant proxy
    # _system'i context'e çekemediğinden ayrı sistem-db sorgusuyla eklenir.
    from core.security import _is_super_admin

    if _is_super_admin(current_user):
        from core.tenant_db import get_system_db

        sys_db = get_system_db()
        sys_q: dict = {"tenant_id": "_system"}
        if acknowledged is not None:
            sys_q["acknowledged"] = acknowledged
        sys_alerts = await sys_db.kbs_alerts.find(sys_q, {"_id": 0}).sort("created_at", -1).to_list(limit)
        if sys_alerts:
            alerts = sorted(
                alerts + sys_alerts,
                key=lambda a: a.get("created_at") or "",
                reverse=True,
            )[:limit]
            unack_count += await sys_db.kbs_alerts.count_documents(
                {"tenant_id": "_system", "acknowledged": False},
            )

    return {"alerts": alerts, "total": len(alerts), "unack_count": unack_count}


@router.post("/alerts/{alert_id}/ack")
async def kbs_alert_ack(
    alert_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_reports")),
):
    """Alarmı görüldü işaretle."""
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")
    with tenant_context(tenant_id):
        result = await db.kbs_alerts.update_one(
            {"tenant_id": tenant_id, "id": alert_id},
            {
                "$set": {
                    "acknowledged": True,
                    "acknowledged_by": current_user.email,
                    "acknowledged_at": _now_iso(),
                }
            },
        )
    if result.matched_count == 0:
        raise HTTPException(404, "Alarm bulunamadı")
    return {"ok": True}


@router.get("/setup-info")
async def kbs_setup_info(current_user: User = Depends(get_current_user)):
    """KBS Agent kurulum bilgileri (Madde 9).

    Otele gönderilen ajan teknisyenine veya bot kullanıcı kurulum
    rehberi olarak gösterilen sabit bilgi paketi (tenant'a özel).
    """
    tenant_id = current_user.tenant_id
    if not tenant_id:
        raise HTTPException(403, "Kullanıcının bir oteli (tenant_id) yok")

    return {
        "tenant_id": tenant_id,
        "api_base": "/api",
        "kbs_base": "/api/kbs",
        "auth_endpoint": "/api/auth/login",
        "auth_payload_format": {
            "hotel_id": "<otelin numerik ID'si, ör: 100001>",
            "username": "kbs-bot",
            "password": "<güçlü parola>",
            "_note": "username = user.username (e-posta DEĞİL). Legacy mod: sadece email+password.",
        },
        "recommended_bot_user": {
            "username_format": "kbs-bot",
            "email_format": "kbs-bot@<oteldomain>.com",
            "role": "frontdesk",
            "required_permissions": ["view_reports"],
            "rotation_policy": "90 gün",
            "creation_steps": [
                "1) Yönetim → Kullanıcılar → Yeni kullanıcı",
                "2) Kullanıcı adı: kbs-bot, E-posta: kbs-bot@<oteldomain>",
                "3) Rol: frontdesk (KBS bildirim izni içerir)",
                "4) Güçlü parola üret, ajan kurulum dosyasında sakla",
                "5) İlk login sonrası /api/kbs/me 200 dönmeli",
            ],
        },
        "endpoints": {
            "me": "GET /api/kbs/me",
            "queue_list": "GET /api/kbs/queue?status=pending",
            "queue_claim": "POST /api/kbs/queue/{id}/claim",
            "queue_complete": "POST /api/kbs/queue/{id}/complete",
            "queue_fail": "POST /api/kbs/queue/{id}/fail",
            "alerts": "GET /api/kbs/alerts?acknowledged=false",
        },
        "headers": {
            "Authorization": "Bearer <jwt_from_login>",
            "Idempotency-Key": "Önerilen (queue/complete/fail için)",
        },
        "test_mode": {
            "env_flag": "KBS_TEST_MODE=1 (PMS server tarafında set edilir)",
            "behavior": "complete'de kbs_reference 'TEST-' ile başlamalı",
            "note": "Sertifika gelmeden test için kullanılır",
        },
        "auto_enqueue": {
            "enabled": os.environ.get("KBS_AUTO_ENQUEUE", "1") != "0",
            "trigger": "atomik check-in/checkout sonrası otomatik kuyruğa alma",
            "disable_env": "KBS_AUTO_ENQUEUE=0",
        },
    }


class KBSCloudSettings(BaseModel):
    user_tc: SecretStr = Field(default=SecretStr(""), max_length=11)
    facility_code: str = Field("", pattern=r"^(|[0-9]{1,19})$")
    password: SecretStr = Field(default=SecretStr(""), max_length=512)
    enabled: bool = False
    live_confirmed: bool = False


@router.get("/cloud/status")
async def kbs_cloud_status(
    current_user: User = Depends(get_current_user), _perm=Depends(require_op("view_reports")),
):
    from core.kbs_cloud import config_query, public_status
    from modules.pms_core.role_permission_service import RolePermissionService

    if not current_user.tenant_id:
        raise HTTPException(403, "Otel bağlamı gerekli")
    status = public_status(await db.kbs_cloud_configs.find_one(config_query(current_user.tenant_id)))
    status["can_manage"] = RolePermissionService().check_permission(
        current_user.role, "manage_secrets", getattr(current_user, "permissions", None),
    )
    return status


@router.put("/cloud/settings")
async def kbs_cloud_save_settings(
    data: KBSCloudSettings, current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_secrets")),
):
    from core.kbs_cloud import save_config
    from core.kbs_jandarma import JandarmaError

    if not current_user.tenant_id:
        raise HTTPException(403, "Otel bağlamı gerekli")
    try:
        result = await save_config(db, current_user.tenant_id, {
            "user_tc": data.user_tc.get_secret_value(), "facility_code": data.facility_code,
            "password": data.password.get_secret_value(), "enabled": data.enabled,
            "live_confirmed": data.live_confirmed,
        }, str(current_user.id))
    except JandarmaError as exc:
        raise HTTPException(409, exc.code) from None
    await log_audit_event(
        tenant_id=current_user.tenant_id, user_id=str(current_user.id), action="kbs.cloud.configure",
        entity_type="kbs_cloud", entity_id=current_user.tenant_id,
        details="Jandarma sunucu gönderimi ayarı güncellendi", db=db,
        after_value={"enabled": result["enabled"], "verified": result["verified"]},
    )
    return result


@router.post("/cloud/verify")
async def kbs_cloud_verify(
    current_user: User = Depends(get_current_user), _perm=Depends(require_op("manage_secrets")),
):
    from core.kbs_cloud import verify_config
    from core.kbs_jandarma import JandarmaError

    if not current_user.tenant_id:
        raise HTTPException(403, "Otel bağlamı gerekli")
    try:
        return await verify_config(db, current_user.tenant_id)
    except JandarmaError as exc:
        raise HTTPException(409, exc.code) from None


@router.get('/booking/{booking_id}/readiness')
async def kbs_booking_readiness(booking_id: str, current_user: User = Depends(get_current_user),
    _perm=Depends(require_op('view_bookings'))):
    from core.kbs_operational_view import visible_stay
    from core.kbs_readiness import booking_readiness
    from security.guest_data_visibility import protect_guest_row

    result = await booking_readiness(db, current_user.tenant_id, booking_id)
    booking = await db.bookings.find_one({'tenant_id': current_user.tenant_id, 'id': booking_id},
        {'_id': 0, 'status': 1, 'check_out': 1, 'checked_out_at': 1})
    visible = (booking or {}).get('status') != 'checked_out' or visible_stay(booking, datetime.now(UTC))
    if not visible:
        result['guests'] = []
    result['operational_visible'] = visible
    return protect_guest_row(result, current_user)


@router.get('/guests/{guest_id}/readiness')
async def kbs_guest_readiness(guest_id: str, current_user: User = Depends(get_current_user),
    _perm=Depends(require_op('view_bookings'))):
    from core.kbs_readiness import identity_issues
    from security.encrypted_lookup import decrypt_guest_doc

    guest = decrypt_guest_doc(await db.guests.find_one({'tenant_id': current_user.tenant_id, 'id': guest_id}, {'_id': 0}))
    if not guest:
        raise HTTPException(404, 'Misafir bulunamadı')
    missing = identity_issues({**guest, 'guest_name': guest.get('name'),
        'birth_date': guest.get('date_of_birth') or guest.get('birth_date')})
    return {'guest_id': guest_id, 'ready': not missing, 'missing_fields': missing}


class KBSGuestIdentity(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    nationality: str | None = Field(None, min_length=2, max_length=60)
    id_type: str | None = Field(None, max_length=50)
    id_number: SecretStr | None = None
    passport_number: SecretStr | None = None
    date_of_birth: str | None = Field(None, max_length=30)
    gender: str | None = Field(None, max_length=20)


@router.put('/booking/{booking_id}/guests/{guest_id}/identity')
async def kbs_update_guest_identity(booking_id: str, guest_id: str, data: KBSGuestIdentity,
    current_user: User = Depends(get_current_user), _perm=Depends(require_op('edit_booking'))):
    from core.kbs_readiness import booking_readiness, identity_issues
    from routers import pms_guests
    from security.encrypted_lookup import decrypt_guest_doc
    from security.guest_data_visibility import user_guest_data_visibility, visibility_mode_for_field

    tid = current_user.tenant_id
    booking = await db.bookings.find_one({'tenant_id': tid, 'id': booking_id}, {'_id': 0, 'guest_id': 1})
    if not booking or (booking.get('guest_id') != guest_id and not await db.booking_guests.find_one({
        'tenant_id': tid, 'booking_id': booking_id, 'guest_id': guest_id}, {'_id': 1})):
        raise HTTPException(404, 'Rezervasyona bağlı misafir bulunamadı')
    guest = decrypt_guest_doc(await db.guests.find_one({'tenant_id': tid, 'id': guest_id}, {'_id': 0}))
    if not guest:
        raise HTTPException(404, 'Misafir bulunamadı')
    changes = data.model_dump(exclude_none=True, exclude_unset=True)
    changes = {k: (v.get_secret_value() if isinstance(v, SecretStr) else v).strip() for k, v in changes.items()}
    changes = {k: v for k, v in changes.items() if v}
    if changes.get('date_of_birth'):
        changes['birth_date'] = changes['date_of_birth']
    if not changes:
        raise HTTPException(422, 'Tamamlanacak kimlik bilgilerini girin')
    policy, _ = user_guest_data_visibility(current_user)
    if any(visibility_mode_for_field(policy, key)[1] != 'full' for key in changes):
        raise HTTPException(403, 'Bu kimlik alanlarını düzenleme yetkiniz yok')
    candidate = {**guest, **changes}
    missing = identity_issues({**candidate, 'guest_name': candidate.get('name'),
        'birth_date': candidate.get('date_of_birth') or candidate.get('birth_date')})
    if missing:
        raise HTTPException(422, {'error': 'kbs_payload_incomplete', 'missing_fields': missing,
            'message': 'KBS için eksik veya geçersiz kimlik alanlarını tamamlayın.'})
    await pms_guests.update_guest(guest_id, changes, current_user=current_user, _=True)
    await log_audit_event(tenant_id=tid, user_id=str(current_user.id), action='kbs.identity.complete',
        entity_type='reservation', entity_id=booking_id, details='KBS kimlik alanları tamamlandı', db=db,
        after_value={'guest_id': guest_id, 'fields': sorted(changes)})
    state = await db.bookings.find_one({'tenant_id': tid, 'id': booking_id}, {'_id': 0, 'status': 1}) or {}
    if state.get('status') in {'checked_in', 'checked_out'}:
        from core.kbs_auto_enqueue import auto_enqueue_kbs

        await auto_enqueue_kbs(tid, booking_id, 'checkin', actor=f'user:{current_user.id}', target_guest_id=guest_id)
        if state['status'] == 'checked_out':
            await auto_enqueue_kbs(tid, booking_id, 'checkout', actor=f'user:{current_user.id}', target_guest_id=guest_id)
    return await booking_readiness(db, tid, booking_id)


@router.get('/notifications')
@router.get('/mobile/notifications')
async def kbs_mobile_notifications(response: Response, limit: int = Query(50, ge=1, le=100), skip: int = Query(0, ge=0, le=100000),
    booking_id: str | None = None, group: str | None = Query(None, pattern="^(sent|not_sent)$"),
    current_user: User = Depends(get_current_user), _perm=Depends(require_op('view_reports'))):
    """Shared mobile/web operational list, two views and no identity payload."""
    from core.kbs_operational_view import operational_notifications
    from modules.pms_core.role_permission_service import RolePermissionService
    from security.guest_data_visibility import protect_guest_row

    if not current_user.tenant_id:
        raise HTTPException(403, 'Otel bağlamı gerekli')
    response.headers['Cache-Control'] = 'no-store'
    result = await operational_notifications(db, current_user.tenant_id, booking_id=booking_id)
    all_items = result.pop('items')
    counts = {key: sum(r['delivery_group'] == key for r in all_items) for key in ('sent', 'not_sent')}
    rows = [r for r in all_items if not group or r['delivery_group'] == group]
    total = len(rows)
    return {**result, 'items': [protect_guest_row(r, current_user) for r in rows[skip:skip + limit]],
        'can_edit': RolePermissionService().check_permission(current_user.role, 'edit_booking', getattr(current_user, 'permissions', None)),
        'counts': counts, 'total': total, 'skip': skip, 'limit': limit, 'has_more': skip + limit < total}
