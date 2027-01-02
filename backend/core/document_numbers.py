"""Consecutive document numbers that two people can never receive twice.

Numbers used to be "how many records exist + 1", so documents created at the
same moment (or after a deletion) shared one number.
"""

from __future__ import annotations

import re

from pymongo import ReturnDocument


async def _highest_used(collection, tenant_id: str, field: str) -> int:
    highest = 0
    async for row in collection.find({"tenant_id": tenant_id, field: {"$type": "string"}}, {"_id": 0, field: 1}):
        # Only the plain running numbers; date/uuid based ones are another series.
        if match := re.fullmatch(r"[A-Z]+-(?:\d{4}-)?(\d{5,6})", row[field]):
            highest = max(highest, int(match[1]))
    return highest


async def next_document_number(db, tenant_id: str, collection_name: str, field: str) -> int:
    """Reserve the next number of a tenant's series; a failed save leaves a gap, never a twin."""
    key = {"_id": f"{tenant_id}:{collection_name}:{field}"}
    counters = db.document_counters
    floor = 0
    if not await counters.find_one(key, {"_id": 1}):
        floor = await _highest_used(getattr(db, collection_name), tenant_id, field)
    row = await counters.find_one_and_update(
        key,
        [{"$set": {"tenant_id": tenant_id, "seq": {"$add": [{"$max": [{"$ifNull": ["$seq", 0]}, floor]}, 1]}}}],
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return int(row["seq"])
