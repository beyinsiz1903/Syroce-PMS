"""Cross-Property Guest & Loyalty Network.

Chain-wide guest profile resolution for multi-property hotel groups.
Mirrors Marriott Bonvoy / Hilton Honors / OPERA Cloud Loyalty:
* Single guest record valid across all properties in a chain
* Search across all chain-member tenants
* Unified profile (lifetime stays, total spend, properties visited)
* Loyalty summary (which guests stay at multiple properties)
* Merge duplicate guest profiles

Chain membership is determined purely by the `tenants.chain_id` field
(siblings share the same chain_id). The `super_admin` role grants no
extra cross-tenant visibility on this endpoint — an unchained tenant
sees only itself even when the caller is a super_admin. This avoids
the F8AH P0 leak where a super_admin on an unchained ops/pilot tenant
saw every tenant in the system.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError

from cache_manager import cache as _cache
from cache_manager import cached as _cached
from core.audit import log_audit_event
from core.security import get_current_user
from core.spa_mice_authz import require_roles
from core.tenant_db import get_system_db
from models.schemas import User, UserRole
from modules.pms_core.chain_access import resolve_chain_properties, tenant_id_from_document
from modules.pms_core.role_permission_service import require_op  # v76 Bug DL
from modules.reservations.services.room_planning import GuestRoomPreferences
from security.guest_data_visibility import user_guest_data_visibility

# Cross-property by definition spans tenants — bypass the per-tenant guard
# by using the raw system motor handle. We re-apply chain scoping ourselves
# via _chain_tenant_ids() on every query.
db = get_system_db()

router = APIRouter(prefix="/api/cross-property", tags=["cross-property"])


# ── Chain resolution ─────────────────────────────────────────────
async def _chain_tenant_ids(current_user: User) -> list[str]:
    _own, tenants = await resolve_chain_properties(current_user, require_headquarters=False, system_db=db)
    return [tenant_id_from_document(t) for t in tenants if tenant_id_from_document(t)]


async def _tenant_name_map(tenant_ids: list[str]) -> dict[str, str]:
    # v97 fix — match by either tenant_id or id (see above).
    cursor = db.tenants.find(
        {"$or": [{"tenant_id": {"$in": tenant_ids}}, {"id": {"$in": tenant_ids}}]},
        {"_id": 0, "tenant_id": 1, "id": 1, "hotel_name": 1, "name": 1, "property_name": 1},
    )
    out: dict[str, str] = {}
    async for t in cursor:
        tid = t.get("tenant_id") or t.get("id")
        if tid:
            out[tid] = t.get("property_name") or t.get("hotel_name") or t.get("name") or tid
    return out


def _invalidate_duplicate_scan(tenant_ids: list[str]) -> None:
    for tenant_id in tenant_ids:
        try:
            _cache.safe_invalidate(tenant_id, "cross_dup_scan")
        except Exception:
            pass


# ── Guest search ─────────────────────────────────────────────────
@router.get("/guests/search")
async def search_chain_guests(
    q: str = Query(..., min_length=2, max_length=100),
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
):
    """Search guests across all chain-member properties by name/email/phone."""
    tenant_ids = await _chain_tenant_ids(current_user)
    safe = re.escape(q.strip())
    rx = {"$regex": safe, "$options": "i"}

    from security.encrypted_lookup import decrypt_guest_doc, guest_pii_regex_or_conditions

    # Dual-read: email/phone are encrypted at-rest, so a plaintext regex alone can
    # never match an encrypted row. guest_pii_regex_or_conditions adds the exact
    # blind-index hash branch (full-value match) while keeping the legacy regex
    # branch for not-yet-backfilled plaintext rows.
    query = {
        "tenant_id": {"$in": tenant_ids},
        "$or": [
            {"name": rx},
            {"first_name": rx},
            {"last_name": rx},
        ]
        + guest_pii_regex_or_conditions("email", q.strip())
        + guest_pii_regex_or_conditions("phone", q.strip()),
    }
    cursor = db.guests.find(
        query,
        {
            "_id": 0,
            "id": 1,
            "guest_id": 1,
            "tenant_id": 1,
            "name": 1,
            "first_name": 1,
            "last_name": 1,
            "email": 1,
            "phone": 1,
            "loyalty_tier": 1,
        },
    ).limit(limit)

    # Decrypt before the plaintext dedupe key derivation + before returning
    # email/phone, so the cross-property match counter works on plaintext and
    # clients never receive AES envelopes.
    raw = [decrypt_guest_doc(g) async for g in cursor]
    name_map = await _tenant_name_map(tenant_ids)

    # cross-property dedupe: count distinct emails/phones appearing in >1 tenant
    by_key: dict[str, set[str]] = {}
    guests_out: list[dict[str, Any]] = []
    for g in raw:
        gid = g.get("id") or g.get("guest_id")
        full_name = g.get("name") or " ".join(x for x in [g.get("first_name"), g.get("last_name")] if x).strip() or "(isimsiz)"
        email = (g.get("email") or "").lower().strip()
        phone = (g.get("phone") or "").strip()
        key = email or phone
        tid = g.get("tenant_id")
        if key and tid:
            by_key.setdefault(key, set()).add(tid)
        guests_out.append(
            {
                "id": gid,
                "name": full_name,
                "email": g.get("email"),
                "phone": g.get("phone"),
                "tenant_id": tid,
                "property_name": name_map.get(tid, tid),
                "loyalty_tier": g.get("loyalty_tier"),
            }
        )

    cross_matches = sum(1 for tids in by_key.values() if len(tids) > 1)
    return {
        "total": len(guests_out),
        "cross_property_matches": cross_matches,
        "chain_size": len(tenant_ids),
        "guests": guests_out,
    }


# ── Unified guest profile ────────────────────────────────────────
@router.get("/guests/profile/{guest_id}")
async def get_unified_profile(
    guest_id: str,
    current_user: User = Depends(get_current_user),
):
    """Resolve all guest records (across the chain) tied to this person and
    return a single merged profile with lifetime stay history."""
    tenant_ids = await _chain_tenant_ids(current_user)

    # 1) Find the seed guest doc within the chain
    seed = await db.guests.find_one(
        {
            "$or": [{"id": guest_id}, {"guest_id": guest_id}],
            "tenant_id": {"$in": tenant_ids},
        },
        {"_id": 0},
    )
    if not seed:
        raise HTTPException(status_code=404, detail="Guest not found in chain")

    from security.encrypted_lookup import decrypt_guest_doc, guest_pii_or_conditions

    # email/phone are encrypted at-rest; decrypt the seed before deriving the
    # equality keys, then dual-read (exact blind-index hash + plaintext) so the
    # same person's encrypted records elsewhere in the chain are still located.
    seed = decrypt_guest_doc(seed)
    email = (seed.get("email") or "").strip().lower()
    phone = (seed.get("phone") or "").strip()

    # 2) Locate every guest doc with the same email/phone in the chain
    or_clauses: list[dict[str, Any]] = []
    if email:
        or_clauses += guest_pii_or_conditions("email", email)
    if phone:
        or_clauses += guest_pii_or_conditions("phone", phone)
    or_clauses.append({"id": guest_id})
    or_clauses.append({"guest_id": guest_id})

    related_cursor = db.guests.find(
        {"tenant_id": {"$in": tenant_ids}, "$or": or_clauses},
        {"_id": 0, "id": 1, "guest_id": 1, "tenant_id": 1},
    )
    related_ids: list[str] = []
    related_tenants: set[str] = set()
    async for g in related_cursor:
        gid = g.get("id") or g.get("guest_id")
        if gid:
            related_ids.append(gid)
        tid = g.get("tenant_id")
        if tid:
            related_tenants.add(tid)

    # 3) Aggregate stay history from bookings
    name_map = await _tenant_name_map(list(related_tenants) or tenant_ids)
    booking_query = {
        "tenant_id": {"$in": tenant_ids},
        "$or": [
            {"guest_id": {"$in": related_ids}} if related_ids else {"guest_id": guest_id},
            {"guest_email": {"$regex": f"^{re.escape(email)}$", "$options": "i"}} if email else {"_no_op": True},
        ],
    }
    bookings_cursor = (
        db.bookings.find(
            booking_query,
            {
                "_id": 0,
                "id": 1,
                "tenant_id": 1,
                "check_in": 1,
                "check_out": 1,
                "room_number": 1,
                "room_type": 1,
                "status": 1,
                "total_amount": 1,
                "nights": 1,
            },
        )
        .sort("check_in", -1)
        .limit(200)
    )

    stay_history: list[dict[str, Any]] = []
    total_spent = 0.0
    total_nights = 0
    properties_seen: set[str] = set()
    async for b in bookings_cursor:
        tid = b.get("tenant_id")
        properties_seen.add(tid or "")
        amt = float(b.get("total_amount") or 0)
        nights = int(b.get("nights") or 0)
        total_spent += amt
        total_nights += nights
        stay_history.append(
            {
                "tenant_id": tid,
                "property_name": name_map.get(tid, tid),
                "check_in": b.get("check_in"),
                "check_out": b.get("check_out"),
                "room_number": b.get("room_number"),
                "room_type": b.get("room_type"),
                "status": b.get("status"),
                "total_amount": amt,
                "nights": nights,
            }
        )

    full_name = seed.get("name") or " ".join(x for x in [seed.get("first_name"), seed.get("last_name")] if x).strip()

    return {
        "guest": {
            "id": seed.get("id") or seed.get("guest_id"),
            "name": full_name,
            "email": seed.get("email"),
            "phone": seed.get("phone"),
            "loyalty_tier": seed.get("loyalty_tier"),
            "preferences": seed.get("preferences", {}),
        },
        "cross_property_records": len(related_ids),
        "linked_tenants": sorted(related_tenants),
        "lifetime_stats": {
            "total_stays": len(stay_history),
            "total_nights": total_nights,
            "total_spent": round(total_spent, 2),
            "properties_count": len([p for p in properties_seen if p]),
        },
        "stay_history": stay_history,
    }


# ── Chain loyalty summary ────────────────────────────────────────
@router.get("/guests/loyalty-summary")
@_cached(ttl=180, key_prefix="cross_loyalty_summary")
async def loyalty_summary(
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_guest_list")),  # v76 Bug DL: PII chain loyalty
):
    """Identify guests appearing at multiple chain properties (loyal travelers)."""
    tenant_ids = await _chain_tenant_ids(current_user)
    name_map = await _tenant_name_map(tenant_ids)

    pipeline = [
        {
            "$match": {
                "tenant_id": {"$in": tenant_ids},
                "email": {"$nin": [None, ""]},
            }
        },
        {
            "$group": {
                # Group encrypted rows by their deterministic _hash_email blind index
                # (AES-GCM ciphertexts never collide), falling back to lowercased
                # plaintext email for legacy/unmigrated rows.
                "_id": {"$ifNull": ["$_hash_email", {"$toLower": "$email"}]},
                "name": {"$first": "$name"},
                "first_name": {"$first": "$first_name"},
                "last_name": {"$first": "$last_name"},
                "email": {"$first": "$email"},
                "tenants": {"$addToSet": "$tenant_id"},
                "total_records": {"$sum": 1},
                "tier": {"$max": "$loyalty_tier"},
            }
        },
        {"$match": {"$expr": {"$gt": [{"$size": "$tenants"}, 1]}}},
        {
            "$project": {
                "_id": 0,
                "email": 1,
                "name": {
                    "$ifNull": [
                        "$name",
                        {
                            "$concat": [
                                {"$ifNull": ["$first_name", ""]},
                                " ",
                                {"$ifNull": ["$last_name", ""]},
                            ]
                        },
                    ]
                },
                "tier": 1,
                "properties_count": {"$size": "$tenants"},
                "tenants": 1,
                "total_records": 1,
            }
        },
        {"$sort": {"properties_count": -1, "total_records": -1}},
        {"$limit": 100},
    ]

    from security.encrypted_lookup import decrypt_guest_doc

    cursor = db.guests.aggregate(pipeline)
    out: list[dict[str, Any]] = []
    async for row in cursor:
        row = decrypt_guest_doc(row)  # email may be ciphertext from the $group $first
        row["properties"] = [{"tenant_id": t, "name": name_map.get(t, t)} for t in row.pop("tenants", [])]
        out.append(row)

    return {
        "chain_size": len(tenant_ids),
        "loyal_guests_count": len(out),
        "loyal_guests": out,
    }


# ── Profile merge ────────────────────────────────────────────────
RoomPreferenceField = Literal["floor_preference", "room_view", "bed_type", "pillow_type"]


class MergeRequest(BaseModel):
    target_guest_id: str = Field(min_length=1, max_length=128)
    keep_field_overrides: dict[str, Any] = Field(default_factory=dict)
    room_preference_choices: dict[RoomPreferenceField, Literal["primary", "duplicate"]] = Field(default_factory=dict)
    preference_review_token: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


_MERGE_OVERRIDE_FIELDS = {
    "name",
    "first_name",
    "last_name",
    "email",
    "phone",
    "loyalty_tier",
    "preferences",
    "vip",
    "company",
}


def _merge_restore_snapshot(document: dict, requested_fields: set[str]) -> dict[str, Any]:
    """Capture raw stored values required to reverse explicit field overrides."""
    companion_fields = {"_hash_email", "_hash_phone", "_ng_name", "_ng_first_name", "_ng_last_name"}
    keys = requested_fields | companion_fields
    return {key: document[key] for key in keys if key in document}


def _preference_updates(primary, duplicate, overrides, *, room_choices=None):
    room_choices = room_choices or {}
    updates = dict(overrides)
    for field in ("preferences", "room_preparation_preferences", "preference_notes"):
        left, right = primary.get(field), duplicate.get(field)
        if field in updates or not right or right == left:
            continue
        if not left:
            updates[field] = right
        elif field == "preference_notes":
            updates[field] = f"{left}\n{right}"
        elif isinstance(left, dict) and isinstance(right, dict):
            combined = dict(left)
            for key, value in right.items():
                if value is None or value == "":
                    continue
                if key not in combined or combined[key] in (None, ""):
                    combined[key] = value
                elif combined[key] != value:
                    if field == "room_preparation_preferences" and key in room_choices:
                        if room_choices[key] == "duplicate":
                            combined[key] = value
                    elif key == "notes" and isinstance(combined[key], str) and isinstance(value, str):
                        combined[key] += "\n" + value
                    else:
                        raise HTTPException(409, "Çelişen misafir tercihlerini gözden geçirin: " + key)
            if combined != left:
                updates[field] = combined
        else:
            raise HTTPException(409, "Farklı biçimlerdeki tercihleri birleştirmeden önce gözden geçirin")
    return updates


_MERGE_ROLES = {UserRole.SUPER_ADMIN, UserRole.ADMIN, UserRole.SUPERVISOR}
_ROOM_PREFERENCES = "room_preparation_preferences"


async def _merge_guest_pair(tenant_ids, primary_id, duplicate_id, *, session=None):
    if primary_id == duplicate_id:
        raise HTTPException(400, "Bir misafir profili kendisiyle birleştirilemez.")
    profiles = []
    for identifier in (primary_id, duplicate_id):
        rows = await db.guests.find({
            "tenant_id": {"$in": tenant_ids}, "archived": {"$ne": True}, "status": {"$ne": "deleted"},
            "$or": [{"id": identifier}, {"guest_id": identifier}],
        }, session=session).limit(2).to_list(2)
        if not rows:
            raise HTTPException(404, "Birleştirilecek misafir profili bulunamadı.")
        if len(rows) > 1:
            raise HTTPException(409, "Misafir kimliği birden fazla profile ait. Kayıtları inceleyin.")
        profiles.append(rows[0])
    if profiles[0]["_id"] == profiles[1]["_id"]:
        raise HTTPException(400, "Bir misafir profili kendisiyle birleştirilemez.")
    return profiles


def _room_preference_review(primary, duplicate):
    left, right = (row.get(_ROOM_PREFERENCES) or {} for row in (primary, duplicate))
    token = hashlib.sha256(json.dumps([
        str(primary["_id"]), str(duplicate["_id"]), left, right,
    ], sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()
    conflicts = []
    if isinstance(left, dict) and isinstance(right, dict):
        for field in GuestRoomPreferences.model_fields:
            a, b = left.get(field), right.get(field)
            if a in (None, "") or b in (None, "") or a == b:
                continue
            try:
                GuestRoomPreferences.model_validate({field: a})
                GuestRoomPreferences.model_validate({field: b})
            except ValidationError:
                continue
            conflicts.append({"field": field, "primary": a, "duplicate": b})
    return token, conflicts


async def _ensure_guest_can_be_archived(duplicate, alias, *, session=None):
    tenant_id = duplicate["tenant_id"]
    aliases = list(filter(None, {duplicate.get("id"), duplicate.get("guest_id"), alias}))
    affected_stays = await db.booking_guests.distinct("booking_id", {
        "tenant_id": tenant_id, "guest_id": {"$in": aliases}, "checkout_date": None,
    }, session=session)
    if await db.bookings.find_one({
        "tenant_id": tenant_id, "status": {"$nin": ["checked_out", "cancelled", "no_show"]},
        "$or": [{"guest_id": {"$in": aliases}, "status": {"$in": ["checked_in", "in_house"]}},
                {"id": {"$in": affected_stays}}],
    }, {"_id": 1}, session=session):
        raise HTTPException(409, "Birleştirilecek misafir açık bir konaklamaya bağlı. Konaklama tamamlanınca yeniden deneyin.")
    return aliases


@router.get("/guests/{primary_id}/merge-preview")
async def preview_guest_merge(
    primary_id: str,
    target_guest_id: str = Query(min_length=1, max_length=128),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    require_roles(current_user, _MERGE_ROLES)
    primary, duplicate = await _merge_guest_pair(await _chain_tenant_ids(current_user), primary_id, target_guest_id)
    await _ensure_guest_can_be_archived(duplicate, target_guest_id)
    token, conflicts = _room_preference_review(primary, duplicate)
    if conflicts and user_guest_data_visibility(current_user)[0]["notes"] != "full":
        raise HTTPException(403, "Çelişen oda tercihlerini incelemek için misafir tercihlerine tam erişim gerekir.")
    return {"preference_review_token": token, "room_preference_conflicts": conflicts}


@router.post("/guests/{primary_id}/merge")
async def merge_guest_profiles(
    primary_id: str,
    payload: MergeRequest,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),  # v100 DW
):
    """Merge a duplicate guest profile into the primary record.

    The duplicate's bookings/folios are repointed to the primary guest_id,
    the duplicate doc is archived, and an audit event is emitted.
    Both records must belong to tenants the caller can access.
    """
    require_roles(current_user, _MERGE_ROLES)
    tenant_ids = await _chain_tenant_ids(current_user)
    merge_id = str(uuid.uuid4())

    async def commit(session):
        primary, duplicate = await _merge_guest_pair(tenant_ids, primary_id, payload.target_guest_id, session=session)
        primary_tenant, dup_tenant = primary["tenant_id"], duplicate["tenant_id"]
        primary_canonical = primary.get("id") or primary_id
        dup_aliases = await _ensure_guest_can_be_archived(duplicate, payload.target_guest_id, session=session)
        token, conflicts = _room_preference_review(primary, duplicate)
        choices = payload.room_preference_choices
        if choices and user_guest_data_visibility(current_user)[0]["notes"] != "full":
            raise HTTPException(403, "Oda tercihlerine tam erişim gerekir.")
        if (payload.preference_review_token and payload.preference_review_token != token) or (choices and not payload.preference_review_token):
            raise HTTPException(409, "Oda tercihleri değişti. Birleştirmeyi yeniden inceleyin.")
        if set(choices) != {conflict["field"] for conflict in conflicts}:
            raise HTTPException(409, "Çelişen her oda tercihi için korunacak değeri seçin.")
        safe = {k: v for k, v in payload.keep_field_overrides.items() if k in _MERGE_OVERRIDE_FIELDS}
        safe = _preference_updates(primary, duplicate, safe, room_choices=choices)
        if safe:
            from security.guest_write import encrypt_guest_update

            safe = encrypt_guest_update(safe, primary)
        # Pin the primary as well as the duplicate during competing merges.
        await db.guests.update_one(
            {"_id": primary["_id"], "tenant_id": primary_tenant},
            {"$set": {**safe, "last_profile_merge_id": merge_id}}, session=session,
        )
        now = datetime.now(UTC).isoformat()
        await db.guests.update_one(
            {"_id": duplicate["_id"], "tenant_id": dup_tenant},
            {"$set": {"archived": True, "archived_at": now, "merged_into": primary_canonical}}, session=session,
        )
        query = {"tenant_id": dup_tenant, "guest_id": {"$in": dup_aliases}}
        update = {"$set": {"guest_id": primary_canonical, "merged_from": payload.target_guest_id}}
        booking_res = await db.bookings.update_many(query, update, session=session)
        folio_res = await db.folios.update_many(query, update, session=session)
        # Recipient-bound consents stay with their original address/number.
        # Profile-scoped records follow the guest, retaining their evidence.
        for alias in dup_aliases:
            for collection in (db.messaging_consents, db.kvkk_consents):
                await collection.update_many(
                    {"tenant_id": dup_tenant, "guest_id": alias},
                    {"$set": {"guest_id": primary_canonical},
                     "$push": {"profile_merge_history": {"id": merge_id, "guest_id": alias}}},
                    session=session,
                )
        names = await _tenant_name_map([primary_tenant, dup_tenant])
        await db.guest_profile_merges.insert_one({
            "id": merge_id, "tenant_id": current_user.tenant_id,
            "primary_tenant_id": primary_tenant, "duplicate_tenant_id": dup_tenant,
            "primary_guest_id": primary_canonical,
            "duplicate_guest_id": duplicate.get("id") or payload.target_guest_id,
            "primary_guest_name": _full_name(primary) or "(isimsiz)",
            "duplicate_guest_name": _full_name(duplicate) or "(isimsiz)",
            "primary_property_name": names.get(primary_tenant, primary_tenant),
            "duplicate_property_name": names.get(dup_tenant, dup_tenant),
            "duplicate_aliases": dup_aliases, "override_fields": sorted(safe),
            "primary_before": {k: primary[k] for k in safe if k in primary},
            "primary_after": safe, "previous_merge_id": primary.get("last_profile_merge_id"),
            "room_preference_choices": choices,
            "status": "completed", "bookings_repointed": booking_res.modified_count,
            "folios_repointed": folio_res.modified_count, "created_at": now, "completed_at": now,
            "created_by": getattr(current_user, "id", None) or "",
        }, session=session)
        return primary_tenant, dup_tenant, booking_res, folio_res

    async with await db.client.start_session() as session:
        primary_tenant, dup_tenant, booking_res, folio_res = await session.with_transaction(commit)
    _invalidate_duplicate_scan(tenant_ids)

    try:
        await log_audit_event(
            current_user.tenant_id,
            user_id=getattr(current_user, "id", None) or "",
            action="cross_property.guest_merge",
            entity_type="guest",
            entity_id=primary_id,
            details="Misafir profili birleştirildi",
            after_value={
                "duplicate_id": payload.target_guest_id,
                "primary_tenant": primary_tenant,
                "duplicate_tenant": dup_tenant,
                "bookings_repointed": booking_res.modified_count,
                "folios_repointed": folio_res.modified_count,
            },
            severity="warning",
        )
    except Exception:
        pass

    return {
        "ok": True,
        "merge_id": merge_id,
        "primary_id": primary_id,
        "archived_id": payload.target_guest_id,
        "bookings_repointed": booking_res.modified_count,
        "folios_repointed": folio_res.modified_count,
    }


@router.get("/guests/merges")
async def list_guest_profile_merges(
    limit: int = Query(20, ge=1, le=100),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_guest_list")),
):
    require_roles(current_user, {UserRole.SUPER_ADMIN, UserRole.ADMIN, UserRole.SUPERVISOR})
    tenant_ids = await _chain_tenant_ids(current_user)
    rows = (
        await db.guest_profile_merges.find(
            {
                "tenant_id": current_user.tenant_id,
                "primary_tenant_id": {"$in": tenant_ids},
                "duplicate_tenant_id": {"$in": tenant_ids},
            },
            {
                "_id": 0,
                "id": 1,
                "primary_guest_id": 1,
                "duplicate_guest_id": 1,
                "primary_guest_name": 1,
                "duplicate_guest_name": 1,
                "primary_property_name": 1,
                "duplicate_property_name": 1,
                "primary_tenant_id": 1,
                "duplicate_tenant_id": 1,
                "status": 1,
                "bookings_repointed": 1,
                "folios_repointed": 1,
                "created_at": 1,
                "completed_at": 1,
                "undone_at": 1,
            },
        )
        .sort("created_at", -1)
        .limit(limit)
        .to_list(limit)
    )
    return {"merges": rows}


@router.post("/guests/merges/{merge_id}/undo")
async def undo_guest_profile_merge(
    merge_id: str,
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("manage_sales")),
):
    """Reverse one completed merge without touching post-merge guest activity."""
    require_roles(current_user, {UserRole.SUPER_ADMIN, UserRole.ADMIN, UserRole.SUPERVISOR})
    tenant_ids = await _chain_tenant_ids(current_user)
    async def commit(session):
        operation = await db.guest_profile_merges.find_one(
            {
                "id": merge_id,
                "tenant_id": current_user.tenant_id,
                "primary_tenant_id": {"$in": tenant_ids},
                "duplicate_tenant_id": {"$in": tenant_ids},
            },
            {"_id": 0}, session=session,
        )
        if not operation:
            raise HTTPException(status_code=404, detail="Birleştirme işlemi bulunamadı")
        if operation.get("status") == "undone":
            raise HTTPException(status_code=409, detail="Birleştirme daha önce geri alındı")
        if operation.get("status") != "completed":
            raise HTTPException(status_code=409, detail="Birleştirme tamamlanmadığı için otomatik geri alınamaz")

        primary_id = operation["primary_guest_id"]
        duplicate_id = operation["duplicate_guest_id"]
        duplicate_tenant = operation["duplicate_tenant_id"]
        tagged_query = {
            "tenant_id": duplicate_tenant,
            "guest_id": primary_id,
            "merged_from": {"$in": operation.get("duplicate_aliases") or [duplicate_id]},
        }
        guest_result = await db.guests.update_one(
            {
                "$or": [{"id": duplicate_id}, {"guest_id": duplicate_id}],
                "tenant_id": duplicate_tenant,
                "merged_into": primary_id,
            },
            {"$set": {"archived": False}, "$unset": {"archived_at": "", "merged_into": ""}}, session=session,
        )
        if guest_result.matched_count == 0:
            raise HTTPException(status_code=409, detail="Arşivlenen profil değişti; güvenli geri alma yapılamadı")
        booking_result = await db.bookings.update_many(
            tagged_query,
            {"$set": {"guest_id": duplicate_id}, "$unset": {"merged_from": ""}}, session=session,
        )
        folio_result = await db.folios.update_many(
            tagged_query,
            {"$set": {"guest_id": duplicate_id}, "$unset": {"merged_from": ""}}, session=session,
        )

        if "primary_after" in operation:
            for alias in operation.get("duplicate_aliases") or [duplicate_id]:
                for collection in (db.messaging_consents, db.kvkk_consents):
                    await collection.update_many(
                        {"tenant_id": duplicate_tenant, "guest_id": primary_id,
                         "profile_merge_history": {"$elemMatch": {"id": merge_id, "guest_id": alias}}},
                        {"$set": {"guest_id": alias}, "$pull": {"profile_merge_history": {"id": merge_id}}},
                        session=session,
                    )

        override_fields = set(operation.get("override_fields") or [])
        primary_before = operation.get("primary_before") or {}
        if override_fields or "primary_after" in operation:
            restore_set = dict(primary_before)
            restore_unset = {key: "" for key in override_fields if key not in primary_before}
            query = {"$or": [{"id": primary_id}, {"guest_id": primary_id}], "tenant_id": operation["primary_tenant_id"]}
            if "primary_after" in operation:
                query.update(operation["primary_after"])
                query["last_profile_merge_id"] = merge_id
                if operation.get("previous_merge_id"):
                    restore_set["last_profile_merge_id"] = operation["previous_merge_id"]
                else:
                    restore_unset["last_profile_merge_id"] = ""
            update: dict[str, Any] = {}
            if restore_set:
                update["$set"] = restore_set
            if restore_unset:
                update["$unset"] = restore_unset
            if update:
                restored = await db.guests.update_one(query, update, session=session)
                if not restored.matched_count:
                    raise HTTPException(409, "Ana profil değişti; birleştirme güvenle geri alınamadı")

        undone_at = datetime.now(UTC).isoformat()
        await db.guest_profile_merges.update_one(
            {"id": merge_id, "tenant_id": current_user.tenant_id, "status": "completed"},
            {"$set": {"status": "undone", "undone_at": undone_at, "undone_by": getattr(current_user, "id", None) or ""}}, session=session,
        )
        return primary_id, duplicate_id, booking_result, folio_result

    async with await db.client.start_session() as session:
        primary_id, duplicate_id, booking_result, folio_result = await session.with_transaction(commit)
    _invalidate_duplicate_scan(tenant_ids)
    try:
        await log_audit_event(
            current_user.tenant_id,
            user_id=getattr(current_user, "id", None) or "",
            action="cross_property.guest_merge_undone",
            entity_type="guest",
            entity_id=primary_id,
            details="Misafir profili birleştirmesi geri alındı",
            after_value={"merge_id": merge_id, "restored_guest_id": duplicate_id},
            severity="warning",
        )
    except Exception:
        pass
    return {
        "ok": True,
        "merge_id": merge_id,
        "bookings_restored": booking_result.modified_count,
        "folios_restored": folio_result.modified_count,
        "guest_restored": True,
    }


# ── v97 Opera-parity: Fuzzy duplicate detection ─────────────────
# Mevcut merge endpoint'i operatör hangi iki kaydı birleştireceğini
# ZATEN biliyor varsayar. Opera Cloud Profile altyapısı ek olarak:
# (a) tüm kayıtları otomatik tarayıp olası duplikat çiftleri puanlar
# (b) tek bir guest için "bu olabilir mi?" candidate listesi sunar
# Bu iki endpoint o boşluğu kapatır. difflib stdlib (rapidfuzz yok).

import difflib as _difflib
from collections import defaultdict as _dd


def _norm_email(e: str | None) -> str:
    return (e or "").strip().lower()


def _norm_phone(p: str | None) -> str:
    if not p:
        return ""
    return "".join(ch for ch in p if ch.isdigit())[-10:]  # son 10 hane


def _full_name(g: dict) -> str:
    n = g.get("name")
    if n:
        return n.strip().lower()
    parts = [g.get("first_name") or "", g.get("last_name") or ""]
    return " ".join(p.strip() for p in parts if p).strip().lower()


def _name_similarity(a: str, b: str) -> float:
    """0..1 arası bayağı eşleşme oranı (SequenceMatcher)."""
    if not a or not b:
        return 0.0
    return _difflib.SequenceMatcher(None, a, b).ratio()


def _score_pair(a: dict, b: dict) -> tuple[float, list[str]]:
    """İki guest doc için duplicate skoru + neden listesi.

    Skorlama (Opera profile match heuristics'a yakın):
      email birebir   → 0.50
      telefon birebir → 0.35
      isim ratio>=.85 → 0.25 * ratio
      isim ratio>=.70 → 0.10 * ratio
    """
    score = 0.0
    reasons: list[str] = []
    ea, eb = _norm_email(a.get("email")), _norm_email(b.get("email"))
    if ea and ea == eb:
        score += 0.50
        reasons.append("email_exact")
    pa, pb = _norm_phone(a.get("phone")), _norm_phone(b.get("phone"))
    if pa and pa == pb:
        score += 0.35
        reasons.append("phone_exact")
    na, nb = _full_name(a), _full_name(b)
    nr = _name_similarity(na, nb)
    if nr >= 0.85:
        score += 0.25 * nr
        reasons.append(f"name_high({nr:.2f})")
    elif nr >= 0.70:
        score += 0.10 * nr
        reasons.append(f"name_medium({nr:.2f})")
    return min(score, 1.0), reasons


async def _duplicate_candidate_pool(tenant_ids: list[str], legacy_limit: int = 2000) -> tuple[list[dict], dict[str, Any]]:
    """Fetch only guests sharing a blind index, plus a bounded legacy pool.

    Encrypted guest rows have deterministic email/phone hashes. Grouping those
    hashes in MongoDB avoids decrypting every guest in a large hotel chain.
    Rows awaiting the encryption backfill are still covered by a bounded legacy
    scan and explicitly reported to callers.
    """
    active_filter = {"$or": [{"archived": {"$exists": False}}, {"archived": False}]}

    async def repeated_hashes(field: str) -> list[str]:
        pipeline = [
            {"$match": {"tenant_id": {"$in": tenant_ids}, field: {"$type": "string"}, **active_filter}},
            {"$group": {"_id": f"${field}", "count": {"$sum": 1}}},
            {"$match": {"count": {"$gt": 1}}},
            {"$limit": 5000},
        ]
        return [row["_id"] async for row in db.guests.aggregate(pipeline) if row.get("_id")]

    email_hashes = await repeated_hashes("_hash_email")
    phone_hashes = await repeated_hashes("_hash_phone")
    projection = {
        "_id": 0,
        "id": 1,
        "guest_id": 1,
        "tenant_id": 1,
        "name": 1,
        "first_name": 1,
        "last_name": 1,
        "email": 1,
        "phone": 1,
        "loyalty_tier": 1,
    }
    hashed_query = {
        "tenant_id": {"$in": tenant_ids},
        "$and": [
            active_filter,
            {"$or": [{"_hash_email": {"$in": email_hashes}}, {"_hash_phone": {"$in": phone_hashes}}]},
        ],
    }
    hashed = await db.guests.find(hashed_query, projection).limit(20000).to_list(20000)
    legacy_query = {
        "tenant_id": {"$in": tenant_ids},
        "$and": [
            active_filter,
            {"_hash_email": {"$exists": False}},
            {"_hash_phone": {"$exists": False}},
            {"$or": [{"email": {"$type": "string"}}, {"phone": {"$type": "string"}}]},
        ],
    }
    legacy = await db.guests.find(legacy_query, projection).limit(legacy_limit + 1).to_list(legacy_limit + 1)
    legacy_truncated = len(legacy) > legacy_limit
    legacy = legacy[:legacy_limit]

    unique: dict[tuple[str, str], dict] = {}
    for guest in hashed + legacy:
        key = (guest.get("tenant_id") or "", guest.get("id") or guest.get("guest_id") or "")
        if key[1]:
            unique[key] = guest
    return list(unique.values()), {
        "strategy": "blind_index_candidates_with_legacy_fallback",
        "repeated_email_hashes": len(email_hashes),
        "repeated_phone_hashes": len(phone_hashes),
        "legacy_rows_scanned": len(legacy),
        "legacy_scan_truncated": legacy_truncated,
    }


@router.get("/duplicates/scan")
@_cached(ttl=600, key_prefix="cross_dup_scan")
async def scan_duplicates(
    min_score: float = Query(0.6, ge=0.3, le=1.0),
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_guest_list")),
):
    """Zincir genelinde olası duplikat çiftleri puanla.

    Önce email/phone üzerinde blocking yaparız (CPU optimum), sonra blok
    içindeki her çift için _score_pair hesaplanır. min_score altındakiler
    elenir. Sonuç merge UI'sındaki 'Önerilen birleştirmeler' listesine
    direkt beslenir.
    """
    require_roles(
        current_user,
        {
            UserRole.SUPER_ADMIN,
            UserRole.ADMIN,
            UserRole.SUPERVISOR,
        },
    )
    tenant_ids = await _chain_tenant_ids(current_user)
    name_map = await _tenant_name_map(tenant_ids)

    # 1) Only fetch hash-collision candidates; keep a bounded fallback for
    # plaintext legacy rows that have not completed the encryption backfill.
    from security.encrypted_lookup import decrypt_guest_doc

    # Decrypt before the _norm_email/_norm_phone blocking + _score_pair + output:
    # AES-GCM ciphertexts differ per row, so bucketing on ciphertext would make
    # the cross-property dedupe blind to every migrated guest.
    candidate_guests, scan_meta = await _duplicate_candidate_pool(tenant_ids)
    all_guests = [decrypt_guest_doc(g) for g in candidate_guests]

    # 2) Blocking — email + phone son 10 hane bucket'ları
    by_email: dict[str, list[int]] = _dd(list)
    by_phone: dict[str, list[int]] = _dd(list)
    for idx, g in enumerate(all_guests):
        e = _norm_email(g.get("email"))
        p = _norm_phone(g.get("phone"))
        if e:
            by_email[e].append(idx)
        if p:
            by_phone[p].append(idx)

    # 3) Aday çiftleri topla (her bucket içindeki tüm çiftler)
    candidate_pairs: set[tuple[int, int]] = set()
    candidate_pairs_truncated = False
    max_bucket_size = 250
    for buckets in (by_email, by_phone):
        for indices in buckets.values():
            if len(indices) < 2:
                continue
            if len(indices) > max_bucket_size:
                candidate_pairs_truncated = True
                indices = indices[:max_bucket_size]
            for i in range(len(indices)):
                for j in range(i + 1, len(indices)):
                    a_i, b_i = indices[i], indices[j]
                    if a_i == b_i:
                        continue
                    pair = (a_i, b_i) if a_i < b_i else (b_i, a_i)
                    candidate_pairs.add(pair)

    # 4) Çiftleri puanla, min_score üstündekileri tut
    scored: list[dict[str, Any]] = []
    for i, j in candidate_pairs:
        a, b = all_guests[i], all_guests[j]
        if a.get("tenant_id") == b.get("tenant_id") and (a.get("id") or a.get("guest_id")) == (b.get("id") or b.get("guest_id")):
            continue
        score, reasons = _score_pair(a, b)
        if score < min_score:
            continue
        scored.append(
            {
                "score": round(score, 3),
                "reasons": reasons,
                "cross_property": a.get("tenant_id") != b.get("tenant_id"),
                "left": {
                    "id": a.get("id") or a.get("guest_id"),
                    "tenant_id": a.get("tenant_id"),
                    "property_name": name_map.get(a.get("tenant_id"), a.get("tenant_id")),
                    "name": _full_name(a) or "(isimsiz)",
                    "email": a.get("email"),
                    "phone": a.get("phone"),
                    "loyalty_tier": a.get("loyalty_tier"),
                },
                "right": {
                    "id": b.get("id") or b.get("guest_id"),
                    "tenant_id": b.get("tenant_id"),
                    "property_name": name_map.get(b.get("tenant_id"), b.get("tenant_id")),
                    "name": _full_name(b) or "(isimsiz)",
                    "email": b.get("email"),
                    "phone": b.get("phone"),
                    "loyalty_tier": b.get("loyalty_tier"),
                },
            }
        )

    scored.sort(key=lambda r: r["score"], reverse=True)
    page = scored[skip : skip + limit]
    return {
        "chain_size": len(tenant_ids),
        "scanned_guests": len(all_guests),
        "candidate_pairs": len(candidate_pairs),
        "candidate_pairs_truncated": candidate_pairs_truncated,
        "matches_count": len(scored),
        "skip": skip,
        "limit": limit,
        "has_more": skip + len(page) < len(scored),
        "truncated": len(scored) > len(page),
        "min_score": min_score,
        "matches": page,
        "scan": scan_meta,
    }


@router.get("/duplicates/suggest/{guest_id}")
async def suggest_duplicates_for(
    guest_id: str,
    min_score: float = Query(0.5, ge=0.3, le=1.0),
    limit: int = Query(10, ge=1, le=50),
    current_user: User = Depends(get_current_user),
    _perm=Depends(require_op("view_guest_list")),
):
    """Belirli bir misafir için olası duplikat adayları döndür.

    Misafir profil sayfasındaki 'Bu kişi şu kayıtlarla aynı olabilir'
    panelini besler. Aday havuzu önce email/phone bucket'ı, yoksa aynı
    soyad bucket'ı ile sınırlanır.
    """
    tenant_ids = await _chain_tenant_ids(current_user)
    seed = await db.guests.find_one(
        {"$or": [{"id": guest_id}, {"guest_id": guest_id}], "tenant_id": {"$in": tenant_ids}},
        {"_id": 0},
    )
    if not seed:
        raise HTTPException(404, "Misafir zincirde bulunamadı")
    name_map = await _tenant_name_map(tenant_ids)

    from security.encrypted_lookup import decrypt_guest_doc, guest_pii_or_conditions

    # email/phone are encrypted at-rest; decrypt the seed before deriving blocking
    # keys so the candidate query is built from plaintext, not ciphertext.
    seed = decrypt_guest_doc(seed)
    se, sp = _norm_email(seed.get("email")), _norm_phone(seed.get("phone"))
    sl = (seed.get("last_name") or "").strip().lower()

    or_clauses: list[dict[str, Any]] = []
    if se:
        # Exact email matches encrypted candidates via the blind-index hash; the
        # plaintext branch still covers legacy not-yet-backfilled rows. (Phone
        # suffix-matching cannot pre-filter encrypted rows — those are reached via
        # the email/last_name branches and scored on decrypted candidates below.)
        or_clauses += guest_pii_or_conditions("email", se)
    if sp:
        # phone son 10 hane benzerliği için son 7 haneye sufix-match deneriz
        # (tam blocking için dataset taraması gerekir; bu pratik bir yaklaşım)
        suffix = sp[-7:]
        or_clauses.append({"phone": {"$regex": re.escape(suffix)}})
    if sl and len(sl) >= 3:
        or_clauses.append({"last_name": {"$regex": f"^{re.escape(sl)}", "$options": "i"}})
    if not or_clauses:
        return {"seed_id": guest_id, "candidates": [], "checked": 0}

    seed_id = seed.get("id") or seed.get("guest_id")
    cursor = db.guests.find(
        {
            "tenant_id": {"$in": tenant_ids},
            "$or": or_clauses,
            "$and": [
                {"$or": [{"archived": {"$exists": False}}, {"archived": False}]},
            ],
        },
        {"_id": 0, "id": 1, "guest_id": 1, "tenant_id": 1, "name": 1, "first_name": 1, "last_name": 1, "email": 1, "phone": 1, "loyalty_tier": 1},
    ).limit(500)
    candidates_raw = [decrypt_guest_doc(g) async for g in cursor]

    candidates: list[dict[str, Any]] = []
    for c in candidates_raw:
        cid = c.get("id") or c.get("guest_id")
        if cid == seed_id:
            continue
        score, reasons = _score_pair(seed, c)
        if score < min_score:
            continue
        candidates.append(
            {
                "score": round(score, 3),
                "reasons": reasons,
                "cross_property": c.get("tenant_id") != seed.get("tenant_id"),
                "id": cid,
                "tenant_id": c.get("tenant_id"),
                "property_name": name_map.get(c.get("tenant_id"), c.get("tenant_id")),
                "name": _full_name(c) or "(isimsiz)",
                "email": c.get("email"),
                "phone": c.get("phone"),
                "loyalty_tier": c.get("loyalty_tier"),
            }
        )

    candidates.sort(key=lambda r: r["score"], reverse=True)
    return {
        "seed_id": seed_id,
        "seed_name": _full_name(seed),
        "checked": len(candidates_raw),
        "candidates": candidates[:limit],
    }
