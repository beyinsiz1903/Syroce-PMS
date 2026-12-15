"""
PMS Guests Router — Extracted from routers/pms.py (Stage 1 decomposition)
Guest CRUD and search with field-level PII encryption.
"""

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

from core.booking_atomicity import is_replica_set_unavailable
from core.database import db
from core.helpers import create_audit_log, require_module
from core.pagination import PaginationParams, paginate
from core.security import get_current_user
from models.schemas import Guest, GuestCreate, User
from modules.pms_core.guest_identity import deduplicate_guest_records, find_existing_guest_by_identity
from modules.pms_core.role_permission_service import require_op
from shared_kernel.idempotency import (
    claim_idempotency,
    complete_idempotency,
    get_idempotency_key,
    release_idempotency,
)

try:
    from security.field_encryption import get_field_encryption_service

    _fenc = get_field_encryption_service()
except Exception:
    _fenc = None

router = APIRouter(prefix="/api", tags=["pms"])

_GUEST_COLLECTION = "guests"


def _encrypt_guest(doc: dict) -> dict:
    """Encrypt PII fields before DB write."""
    if _fenc:
        return _fenc.encrypt_document(doc, collection=_GUEST_COLLECTION)
    return doc


def _decrypt_guest(doc: dict) -> dict:
    """Decrypt PII fields after DB read."""
    if _fenc and doc:
        doc = _fenc.decrypt_document(doc, collection=_GUEST_COLLECTION)
    if doc:
        # Never surface the internal trigram token array in API responses.
        from security.search_ngram import strip_ngram_fields

        strip_ngram_fields(doc)
    return doc


def _protect_guest_for_user(doc: dict, user: User, *, model_safe: bool = False) -> dict:
    """Apply the employee's field policy before guest data leaves the API."""
    from security.guest_data_visibility import protect_guest_row

    protected = protect_guest_row(doc, user)
    # ``GET /pms/guests`` retains its long-standing Guest response schema,
    # where name is required.  The sentinel reveals no guest value.
    if model_safe and not protected.get("name"):
        protected["name"] = "Gizli misafir"
    return protected


@router.post("/pms/guests", response_model=Guest)
async def create_guest(
    guest_data: GuestCreate,
    request: Request,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    # Optional Idempotency-Key replay protection: same key returns the original
    # guest object instead of creating a duplicate (e.g. on UI double-submit).
    idem_key = get_idempotency_key(request)
    lock_id = None
    if idem_key:
        claim = await claim_idempotency(
            db,
            tenant_id=current_user.tenant_id,
            scope="guest_create",
            idempotency_key=idem_key,
        )
        if claim["status"] == "replay":
            # Cache only stored {id, tenant_id} (no PII); re-fetch the encrypted
            # guest doc, decrypt, and return the same shape the original POST did.
            replay = claim["response"] or {}
            replay_id = replay.get("id")
            if replay_id:
                doc = await db.guests.find_one({"id": replay_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
                if doc:
                    return _protect_guest_for_user(_decrypt_guest(doc), current_user, model_safe=True)
            # Cache pointer is stale (guest was hard-deleted out of band) —
            # fall through to a fresh insert under the same key.
        elif claim["status"] == "in_flight":
            raise HTTPException(
                status_code=409,
                detail="Ayni Idempotency-Key ile baska bir istek isleniyor",
            )
        lock_id = claim.get("lock_id")

    try:
        existing_guest = await find_existing_guest_by_identity(
            db.guests,
            current_user.tenant_id,
            guest_data.model_dump(),
        )
        if existing_guest:
            if lock_id:
                await complete_idempotency(
                    db,
                    lock_id=lock_id,
                    response_body={"id": existing_guest["id"], "tenant_id": current_user.tenant_id},
                )
            return _protect_guest_for_user(existing_guest, current_user, model_safe=True)

        guest = Guest(tenant_id=current_user.tenant_id, **guest_data.model_dump())
        guest_dict = guest.model_dump()
        guest_dict["created_at"] = guest_dict["created_at"].isoformat()
        guest_dict_to_store = _encrypt_guest(guest_dict.copy())
        # Plaintext name companions for index-serviceable prefix search (name is
        # NOT encrypted, so this is safe). Keeps every new guest prefix-searchable.
        from security.search_normalize import apply_collection_normalized_fields

        apply_collection_normalized_fields(guest_dict_to_store, collection="guests")
        async def persist(session=None):
            insert_options = {"session": session} if session is not None else {}
            await db.guests.insert_one(guest_dict_to_store, **insert_options)
            await create_audit_log(
                guest.tenant_id, current_user, "guest_created", "guest", guest.id, session=session,
            )
            if guest.scanned_via_quick_id:
                await db.audit_logs.insert_one(
                    {
                        "tenant_id": current_user.tenant_id,
                        "actor_id": current_user.id,
                        "action": "guest_created_via_quickid",
                        "target_id": guest.id,
                        "details": {"guest_name": guest.name, "kvkk_consent": guest.kvkk_consent},
                        "created_at": datetime.now(UTC),
                    },
                    **insert_options,
                )

        try:
            async with await db.client.start_session() as session:
                await session.with_transaction(persist)
        except Exception as exc:
            if not is_replica_set_unavailable(exc):
                raise
            await persist()

        if lock_id:
            # Persist ONLY the guest id + tenant in the idempotency cache to
            # avoid leaking PII outside the encrypted `guests` collection.
            # Replay handler re-fetches & decrypts from `guests` instead.
            await complete_idempotency(
                db,
                lock_id=lock_id,
                response_body={"id": guest.id, "tenant_id": current_user.tenant_id},
            )
        return _protect_guest_for_user(guest.model_dump(), current_user, model_safe=True)
    except Exception as exc:
        if lock_id:
            await release_idempotency(db, lock_id=lock_id, error=str(exc))
        raise


@router.get("/pms/guests", response_model=list[Guest])
async def get_guests(
    response: Response,
    # v97 perf — default 1000 → 50. 373 guest x _decrypt_guest sırf
    # liste için 940ms harcıyordu. Frontend zaten paginate ediyor;
    # max_limit 5000 olarak duruyor (export gibi nadir durumlar için).
    p: PaginationParams = Depends(paginate(default_limit=50, max_limit=5000)),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
    _perm=Depends(require_op("view_guest_list")),  # v71 Bug DH (PII)
):
    limit, offset = p.limit, p.offset
    query = {
        "tenant_id": current_user.tenant_id,
        "archived": {"$ne": True},
        "status": {"$ne": "deleted"},
    }
    total = await db.guests.count_documents(query)
    response.headers["X-Total-Count"] = str(total)
    response.headers["X-Limit"] = str(limit)
    response.headers["X-Offset"] = str(offset)
    guests_raw = await db.guests.find(query, {"_id": 0}).sort("name", 1).skip(offset).limit(limit).to_list(limit)

    # Map database fields to model fields
    guests = []
    for guest in guests_raw:
        guest = _decrypt_guest(guest)

        # Combine first_name and last_name into name if they exist
        if "first_name" in guest and "last_name" in guest:
            guest["name"] = f"{guest.get('first_name', '')} {guest.get('last_name', '')}".strip()
        elif "name" not in guest:
            guest["name"] = guest.get("email", "Unknown")

        # Use passport_number as id_number if id_number doesn't exist
        if "id_number" not in guest and "passport_number" in guest:
            guest["id_number"] = guest.get("passport_number", "")
        elif "id_number" not in guest:
            guest["id_number"] = ""

        guests.append(_protect_guest_for_user(guest, current_user, model_safe=True))

    return guests


async def _find_guest_matches(tenant_id: str, q: str, limit: int):
    # Null byte ve diger kontrol karakterlerini temizle (MongoDB regex null byte kabul etmez)
    q = q.replace("\x00", "").strip()
    if not q or len(q) < 2:
        return []
    # DoS guard: cok uzun query string mongo regex compile'i patlatabilir
    if len(q) > 200:
        q = q[:200]

    import re as _re

    from security.search_normalize import prefix_conditions

    # Plaintext name fields use an index-serviceable anchored prefix RANGE on the
    # `<field>_lower` companion fields (backed by (tenant_id, <field>_lower)
    # indexes), replacing the un-indexable unanchored case-insensitive regex scan
    # that drove the Atlas query-targeting alert. (Behavior change: substring ->
    # "starts typing a name" prefix.)
    name_conditions = prefix_conditions(["name", "first_name", "last_name"], q)
    from modules.pms_core.frontdesk_presentation import guest_alias_conditions

    name_conditions += guest_alias_conditions(tenant_id, q)

    # Build search conditions supporting both encrypted and plaintext fields
    if _fenc:
        # Pass RAW q: build_search_query hashes it for the _hash_<field> index
        # match and escapes internally for its regex branch. Escaping here would
        # break the HMAC match for emails/ids (chars like ".").
        encrypted_conditions = _fenc.build_search_query(
            collection=_GUEST_COLLECTION,
            search_fields=["email", "phone", "id_number", "passport_number"],
            search_value=q,
        )
        query = {
            "tenant_id": tenant_id,
            "archived": {"$ne": True},
            "status": {"$ne": "deleted"},
            "$or": name_conditions + encrypted_conditions,
        }
    else:
        safe_q = _re.escape(q)
        regex = {"$regex": safe_q, "$options": "i"}
        query = {
            "tenant_id": tenant_id,
            "archived": {"$ne": True},
            "status": {"$ne": "deleted"},
            "$or": name_conditions
            + [
                {"email": regex},
                {"phone": regex},
                {"id_number": regex},
                {"passport_number": regex},
            ],
        }

    # Primary precise query: name PREFIX range + encrypted-PII hash/dual-read.
    fetch_limit = min(100, max(limit, limit * 3))
    primary = await db.guests.find(query, {"_id": 0}).sort("name", 1).limit(fetch_limit).to_list(fetch_limit)

    # Secondary INFIX (substring) query on the plaintext-name trigram companion
    # `_ng_name` (>= 3 chars). Trigram `$all` is index-served by the
    # (tenant_id, _ng_name) multikey index but can over-match (it ignores
    # adjacency / word order), so every candidate is re-verified with a
    # contiguous substring check before being merged in. This is what lets a
    # receptionist type the MIDDLE of a name ("ladi" -> "Vladimir") — the prefix
    # path above only catches "starts typing".
    from security.search_ngram import ngram_all_condition, ngram_match

    ng_cond = ngram_all_condition(q, collection=_GUEST_COLLECTION)
    guests_raw = primary
    if ng_cond:
        seen = {g.get("id") for g in primary}
        ng_rows = (
            await db.guests.find(
                {"tenant_id": tenant_id, "archived": {"$ne": True}, "status": {"$ne": "deleted"}, **ng_cond},
                {"_id": 0},
            )
            .sort("name", 1)
            .limit(fetch_limit)
            .to_list(fetch_limit)
        )
        extras = [r for r in ng_rows if r.get("id") not in seen and ngram_match(r, q, collection=_GUEST_COLLECTION)]
        if extras:
            guests_raw = primary + extras
            guests_raw.sort(key=lambda g: (g.get("name") or "").lower())
            guests_raw = guests_raw[:fetch_limit]

    decrypted_results = []
    for g in guests_raw:
        g = _decrypt_guest(g)
        if "first_name" in g and "last_name" in g:
            g["name"] = f"{g.get('first_name', '')} {g.get('last_name', '')}".strip()
        elif "name" not in g:
            g["name"] = g.get("email", "Unknown")
        if "id_number" not in g:
            g["id_number"] = g.get("passport_number", "")
        decrypted_results.append(g)

    return decrypted_results


@router.get("/pms/guests/profile-search", response_model=list[Guest])
async def search_guest_profiles(
    q: str = Query(..., min_length=2, max_length=200),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
    _perm=Depends(require_op("view_guest_list")),
):
    # A merge picker must keep distinct profile IDs even for the same person.
    rows = await _find_guest_matches(current_user.tenant_id, q, 100)
    return [_protect_guest_for_user(row, current_user, model_safe=True) for row in rows]


@router.get("/pms/guests/search")
async def search_guests(
    q: str = "",
    p: PaginationParams = Depends(paginate(default_limit=10, max_limit=100)),
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    limit = p.limit
    """Misafir arama: ad, e-posta, telefon veya kimlik numarasina gore arar."""
    decrypted_results = await _find_guest_matches(current_user.tenant_id, q, limit)
    results = []
    for g in deduplicate_guest_records(decrypted_results)[:limit]:
        results.append(
            _protect_guest_for_user(
                {
                    "id": g.get("id", ""),
                    "name": g.get("name", ""),
                    "email": g.get("email", ""),
                    "phone": g.get("phone", ""),
                    "id_number": g.get("id_number", ""),
                    "vip_status": g.get("vip_status", False),
                    "total_stays": g.get("total_stays", 0),
                },
                current_user,
            )
        )
    return results


@router.get("/pms/guests/{guest_id}")
async def get_guest_by_id(
    guest_id: str,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    guest = await db.guests.find_one({"id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not guest:
        raise HTTPException(status_code=404, detail="Misafir bulunamadi")
    guest = _decrypt_guest(guest)
    if "first_name" in guest and "last_name" in guest:
        guest["name"] = f"{guest.get('first_name', '')} {guest.get('last_name', '')}".strip()
    elif "name" not in guest:
        guest["name"] = guest.get("email", "Unknown")
    if "id_number" not in guest:
        guest["id_number"] = guest.get("passport_number", "")
    return _protect_guest_for_user(guest, current_user)


@router.put("/pms/guests/{guest_id}")
async def update_guest(
    guest_id: str,
    data: dict,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    guest = await db.guests.find_one({"id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not guest:
        raise HTTPException(status_code=404, detail="Misafir bulunamadi")
    allowed = {
        "name",
        "email",
        "phone",
        "id_type",
        "id_number",
        "passport_number",
        "nationality",
        "date_of_birth",
        "birth_date",
        "address",
        "city",
        "postal_code",
        "country",
        "gender",
        "notes",
        "id_issue_date",
        "id_expiry_date",
        "id_issuing_authority",
        # v95+ VIP / Alarm alanları
        "vip_status",
        "allergies",
        "dietary_restrictions",
        "pillow_preference",
        "room_preference",
        "important_notes",
        "anniversary_date",
        "birthday",
        # v95+ Kara liste (madde 7)
        "blacklisted",
        "blacklist_reason",
    }
    from security.guest_data_visibility import user_guest_data_visibility, visibility_mode_for_field

    visibility_policy, _policy_source = user_guest_data_visibility(current_user)
    update_fields = {}
    for key, value in data.items():
        if key not in allowed:
            continue
        field_key, mode = visibility_mode_for_field(visibility_policy, key)
        # A form populated from a masked/hidden response must not be able to
        # overwrite the real stored value with its placeholder or an empty
        # value.  Non-sensitive operational fields remain editable.
        if field_key and mode != "full":
            continue
        update_fields[key] = value
    if not update_fields:
        raise HTTPException(status_code=400, detail="Guncellenecek alan bulunamadi")

    # Companion name_lower updates (computed from the plaintext name before
    # encryption — name is NOT encrypted). Keeps prefix search consistent on rename.
    from security.search_ngram import ngram_set_for_update_merged
    from security.search_normalize import normalized_set_for_update

    _norm = normalized_set_for_update(update_fields, collection="guests")
    # The combined _ng_name must reflect ALL name fields, not just the changed
    # subset, or a name-only rename drops the other name fields' infix trigrams
    # (guest stops being findable by surname). Recompute from the merged doc.
    _norm.update(ngram_set_for_update_merged(guest, update_fields, collection="guests"))

    # Encrypt PII fields in the update
    update_fields = _encrypt_guest(update_fields)
    update_fields.update(_norm)

    await db.guests.update_one(
        {"id": guest_id, "tenant_id": current_user.tenant_id},
        {"$set": update_fields},
    )
    updated = await db.guests.find_one({"id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    return _protect_guest_for_user(_decrypt_guest(updated), current_user)


@router.delete("/pms/guests/{guest_id}")
async def delete_guest(
    guest_id: str,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
    _perm=Depends(require_op("manage_sales")),
):
    """Soft-delete a guest record.

    We never hard-delete because guests are referenced by historical bookings,
    folios, and KBS submissions. The record is marked deleted and excluded from
    list/search responses by downstream filters when they choose to honor it.
    Active bookings (confirmed / checked_in / guaranteed) block deletion to
    prevent breaking referential integrity for in-flight stays.
    """
    from datetime import UTC, datetime

    guest = await db.guests.find_one({"id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not guest:
        raise HTTPException(status_code=404, detail="Misafir bulunamadi")

    active = await db.bookings.count_documents(
        {
            "tenant_id": current_user.tenant_id,
            "guest_id": guest_id,
            "status": {"$in": ["confirmed", "guaranteed", "checked_in"]},
        }
    )
    if active > 0:
        raise HTTPException(
            status_code=409,
            detail=f"Aktif {active} rezervasyonu olan misafir silinemez",
        )

    await db.guests.update_one(
        {"id": guest_id, "tenant_id": current_user.tenant_id},
        {
            "$set": {
                "status": "deleted",
                "deleted_at": datetime.now(UTC).isoformat(),
                "deleted_by": getattr(current_user, "id", None),
            }
        },
    )
    return {"success": True, "guest_id": guest_id, "soft_deleted": True}


@router.get("/pms/guests-blacklist-scan")
async def blacklist_scan(
    id_number: str = "",
    email: str = "",
    phone: str = "",
    name: str = "",
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """Yeni rezervasyon/misafir oncesinde kara liste taramasi.
    Verilen kimlik/email/telefon ile eslesen blacklisted misafir varsa dondurur.
    """
    or_clauses: list[dict] = []
    # PII alanlari sifreli olabilir; _fenc varsa build_search_query kullan
    enc_pairs: list[tuple[str, str]] = []
    if id_number:
        enc_pairs.append(("id_number", id_number.strip()))
    if email:
        enc_pairs.append(("email", email.strip().lower()))
    if phone:
        digits = "".join(ch for ch in phone if ch.isdigit())
        if digits:
            enc_pairs.append(("phone", digits[-9:] if len(digits) >= 9 else digits))
    if _fenc:
        for field, val in enc_pairs:
            try:
                or_clauses.extend(
                    _fenc.build_search_query(
                        collection=_GUEST_COLLECTION,
                        search_fields=[field],
                        search_value=val,
                    )
                )
            except Exception:
                or_clauses.append({field: val})
    else:
        for field, val in enc_pairs:
            or_clauses.append({field: val})
    if name and len(name.strip()) >= 4:
        or_clauses.append({"name": {"$regex": name.strip(), "$options": "i"}})
    if not or_clauses:
        return {"matches": [], "blacklisted": False}
    q = {
        "tenant_id": current_user.tenant_id,
        "blacklisted": True,
        "$or": or_clauses,
    }
    matches = []
    async for g in db.guests.find(q, {"_id": 0}).limit(10):
        g = _decrypt_guest(g)
        matches.append(
            {
                "id": g.get("id"),
                "name": g.get("name"),
                "email": g.get("email"),
                "phone": g.get("phone"),
                "id_number": g.get("id_number"),
                "blacklist_reason": g.get("blacklist_reason"),
            }
        )
    return {"matches": matches, "blacklisted": bool(matches)}


@router.get("/pms/guests/{guest_id}/highlights")
async def get_guest_highlights(
    guest_id: str,
    current_user: User = Depends(get_current_user),
    _: None = Depends(require_module("pms")),
):
    """Misafir alarm ve onemli bilgiler — check-in oncesi pop-up icin.

    Donus: vip / repeat / blacklist / allergies / preferences /
    special_dates_today (yildonumu/dogum gunu yakin mi) / total_stays /
    last_visit_date / important_notes / has_alerts (en az bir uyari var mi).
    """
    from datetime import UTC, date, datetime

    guest = await db.guests.find_one({"id": guest_id, "tenant_id": current_user.tenant_id}, {"_id": 0})
    if not guest:
        raise HTTPException(status_code=404, detail="Misafir bulunamadi")
    guest = _decrypt_guest(guest)

    # Tekrar misafir tespiti — total_stays alanı yoksa bookings'ten say
    total_stays = guest.get("total_stays") or 0
    if not total_stays:
        total_stays = await db.bookings.count_documents(
            {
                "tenant_id": current_user.tenant_id,
                "guest_id": guest_id,
                "status": {"$in": ["checked_out", "checked_in"]},
            }
        )

    # Son ziyaret
    last_visit = guest.get("last_visit_date")
    if not last_visit:
        last = await db.bookings.find_one(
            {"tenant_id": current_user.tenant_id, "guest_id": guest_id, "status": {"$in": ["checked_out", "checked_in"]}},
            sort=[("check_out", -1)],
            projection={"check_out": 1, "_id": 0},
        )
        if last:
            co = last.get("check_out")
            last_visit = co[:10] if isinstance(co, str) else None

    # Yildonumu / dogum gunu yakinligi (±3 gun)
    today = datetime.now(UTC).date()
    special_today = []
    for label, key in (("Doğum Günü", "birthday"), ("Yıldönümü", "anniversary_date")):
        raw = guest.get(key)
        if not raw or len(raw) < 4:
            continue
        try:
            mm, dd = raw[:5].split("-") if "-" in raw[:5] else (raw[:2], raw[2:4])
            ev = date(today.year, int(mm), int(dd))
            delta = (ev - today).days
            if -3 <= delta <= 3:
                special_today.append(
                    {
                        "type": label,
                        "date": ev.isoformat(),
                        "days_until": delta,
                    }
                )
        except (ValueError, TypeError):
            continue

    alerts = []
    if guest.get("blacklisted"):
        alerts.append({"level": "danger", "type": "blacklist", "message": "Kara liste: " + (guest.get("blacklist_reason") or "Sebep belirtilmedi")})
    if guest.get("vip_status"):
        alerts.append({"level": "gold", "type": "vip", "message": "VIP misafir"})
    if total_stays >= 2:
        alerts.append({"level": "info", "type": "repeat", "message": f"Tekrar misafir — {total_stays}. ziyareti"})
    if guest.get("allergies"):
        alerts.append({"level": "warning", "type": "allergy", "message": "Alerji: " + guest["allergies"]})
    if guest.get("important_notes"):
        alerts.append({"level": "warning", "type": "note", "message": guest["important_notes"]})
    for sp in special_today:
        when = "bugün" if sp["days_until"] == 0 else (f"{abs(sp['days_until'])} gün {'sonra' if sp['days_until'] > 0 else 'önce'}")
        alerts.append({"level": "gold", "type": "special_date", "message": f"{sp['type']} {when} ({sp['date']})"})

    return {
        "guest_id": guest_id,
        "vip_status": bool(guest.get("vip_status")),
        "blacklisted": bool(guest.get("blacklisted")),
        "blacklist_reason": guest.get("blacklist_reason"),
        "total_stays": total_stays,
        "last_visit_date": last_visit,
        "allergies": guest.get("allergies"),
        "dietary_restrictions": guest.get("dietary_restrictions"),
        "pillow_preference": guest.get("pillow_preference"),
        "room_preference": guest.get("room_preference"),
        "important_notes": guest.get("important_notes"),
        "anniversary_date": guest.get("anniversary_date"),
        "birthday": guest.get("birthday"),
        "special_dates": special_today,
        "alerts": alerts,
        "has_alerts": len(alerts) > 0,
    }
