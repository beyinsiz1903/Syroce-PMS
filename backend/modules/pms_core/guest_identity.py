"""Canonical guest identity matching used by PMS creation and search flows."""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any

from fastapi import HTTPException

from security.encrypted_lookup import decrypt_guest_doc, guest_pii_or_conditions

_PLACEHOLDER_EMAIL_SUFFIX = "@placeholder.local"


def _clean_text(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def _clean_phone(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _clean_document(value: Any) -> str:
    return re.sub(r"[^0-9a-z]", "", str(value or "").casefold())


def guest_identity_tokens(guest: dict[str, Any], *, include_name_fallback: bool = False) -> set[str]:
    """Build privacy-safe in-memory comparison tokens from a decrypted guest."""
    tokens: set[str] = set()
    name = _clean_text(guest.get("name") or f"{guest.get('first_name', '')} {guest.get('last_name', '')}")
    document = _clean_document(guest.get("id_number") or guest.get("passport_number"))
    if document:
        tokens.add(f"document:{document}")

    email = _clean_text(guest.get("email"))
    if email and not email.endswith(_PLACEHOLDER_EMAIL_SUFFIX):
        tokens.add(f"email:{email}|name:{name}" if name else f"email:{email}")

    phone = _clean_phone(guest.get("phone"))
    if len(phone) >= 7:
        tokens.add(f"phone:{phone}|name:{name}" if name else f"phone:{phone}")

    if not tokens and include_name_fallback:
        if name:
            tokens.add(f"name-only:{name}")
    return tokens


def _name_parts(value: Any) -> list[str]:
    text = str(value or "").replace("ı", "i").replace("İ", "I")
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
    return re.findall(r"[a-z0-9]+", plain)


def names_may_be_same_person(first: Any, second: Any) -> bool:
    """Tolerate spelling, a missing middle name and a changed surname.

    A shared surname alone is not enough: that is how relatives look.
    """
    left, right = _name_parts(first), _name_parts(second)
    if not left or not right:
        return True
    if "".join(left) == "".join(right) or sorted(left) == sorted(right):
        return True
    given_left, given_right = left[:-1] or left, right[:-1] or right
    return any(SequenceMatcher(None, a, b).ratio() >= 0.8 for a in given_left for b in given_right)


def ensure_document_owner_matches(existing: dict[str, Any], candidate: dict[str, Any]) -> None:
    """Stop when a document number belongs to a differently named guest.

    A mistyped number would otherwise silently attach the stay to someone else.
    """
    documents = {
        token
        for token in guest_identity_tokens(existing) & guest_identity_tokens(candidate)
        if token.startswith("document:")
    }
    registered = existing.get("name") or f"{existing.get('first_name', '')} {existing.get('last_name', '')}".strip()
    if not documents or names_may_be_same_person(registered, candidate.get("name")):
        return
    initials = " ".join(f"{part[0]}***" for part in str(registered).split())
    raise HTTPException(
        status_code=409,
        detail=(
            f"Bu kimlik numarası başka bir misafire kayıtlı ({initials}). "
            "Numarayı kontrol edin; doğruysa kayıtlı misafiri seçin."
        ),
    )


def ensure_valid_national_id(candidate: dict[str, Any], stored: dict[str, Any] | None = None) -> None:
    """Refuse a mistyped Turkish identity number before it is saved.

    Foreign documents are never checked, and a number that is already on file
    does not block an unrelated edit of the same guest.
    """
    from core.kbs_payload_validation import _is_turkish_nationality
    from services.quick_id_embedded import _is_valid_tckn

    if "id_number" not in candidate:
        return
    number = str(candidate.get("id_number") or "").strip()
    if not number or (stored and number == str(stored.get("id_number") or "").strip()):
        return
    merged = {**(stored or {}), **{key: value for key, value in candidate.items() if value is not None}}
    nationality = str(merged.get("nationality") or "").strip()
    id_type = str(merged.get("id_type") or "").strip().lower()
    if not _is_turkish_nationality(nationality):
        return
    if id_type not in {"tc", "tckn", "tc_kimlik", "national_id"} and (id_type or not nationality):
        return
    if not _is_valid_tckn(number):
        raise HTTPException(422, "T.C. kimlik numarası geçersiz; kimlik belgesinden kontrol edin")


def _canonical_guest_rank(guest: dict[str, Any]) -> tuple:
    identity_count = len(guest_identity_tokens(guest))
    return (
        int(guest.get("total_stays") or 0),
        float(guest.get("total_spend") or 0),
        identity_count,
        str(guest.get("updated_at") or guest.get("created_at") or ""),
    )


def deduplicate_guest_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse search-only duplicates while keeping the strongest profile.

    Strong identifiers (document, e-mail, phone) drive identity matching. When
    historical quick-booking rows contain no identifier at all, identical
    normalized names are collapsed only in the suggestion list; no database
    records are merged on name alone.
    """
    groups: list[tuple[set[str], dict[str, Any]]] = []
    for record in records:
        tokens = guest_identity_tokens(record, include_name_fallback=True)
        matching_indexes = [index for index, (known, _guest) in enumerate(groups) if known & tokens]
        if not matching_indexes:
            groups.append((set(tokens), record))
            continue

        first = matching_indexes[0]
        merged_tokens = set(tokens)
        candidates = [record]
        for index in reversed(matching_indexes):
            known, guest = groups.pop(index)
            merged_tokens.update(known)
            candidates.append(guest)
        canonical = max(candidates, key=_canonical_guest_rank)
        groups.insert(first, (merged_tokens, canonical))

    return [guest for _tokens, guest in groups]


def guest_identity_conditions(candidate: dict[str, Any]) -> list[dict]:
    """Shared encrypted/plaintext candidate query for interactive and bulk use."""
    branches: list[dict] = []
    for field in ("id_number", "passport_number", "email", "phone"):
        raw = str(candidate.get(field) or "").strip()
        if not raw or (field == "email" and raw.casefold().endswith(_PLACEHOLDER_EMAIL_SUFFIX)):
            continue
        variants = {raw}
        if field in {"id_number", "passport_number"}:
            variants.add(_clean_document(raw))
        elif field == "phone":
            variants.add(_clean_phone(raw))
        elif field == "email":
            variants.add(_clean_text(raw))
        for variant in variants:
            if variant:
                branches.extend(guest_pii_or_conditions(field, variant))
    return branches


async def find_existing_guest_by_identity(guest_collection, tenant_id: str, candidate: dict[str, Any]) -> dict[str, Any] | None:
    """Find a tenant-local guest by strong identity, never by name alone."""
    candidate_tokens = guest_identity_tokens(candidate)
    branches = guest_identity_conditions(candidate)
    if not candidate_tokens or not branches:
        return None

    query = {
        "tenant_id": tenant_id,
        "archived": {"$ne": True},
        "status": {"$ne": "deleted"},
        "$or": branches,
    }
    rows = await guest_collection.find(query, {"_id": 0}).limit(50).to_list(50)
    candidate_name = _clean_text(candidate.get("name"))
    matches: list[dict[str, Any]] = []
    for raw_guest in rows:
        guest = decrypt_guest_doc(raw_guest)
        shared = candidate_tokens & guest_identity_tokens(guest)
        if not shared:
            continue
        document_match = any(token.startswith("document:") for token in shared)
        guest_name = _clean_text(guest.get("name") or f"{guest.get('first_name', '')} {guest.get('last_name', '')}")
        if document_match or not candidate_name or not guest_name or candidate_name == guest_name:
            matches.append(guest)
    return max(matches, key=_canonical_guest_rank) if matches else None
