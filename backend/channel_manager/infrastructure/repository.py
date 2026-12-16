"""
Channel Manager Repository - MongoDB persistence for all channel manager entities.
Centralized data access layer with tenant isolation enforced at every query.
"""

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

from core.database import db

logger = logging.getLogger("channel_manager.repository")

# Collection names
CONNECTORS = "cm_connectors"
EXTERNAL_PROPERTIES = "cm_external_properties"
EXTERNAL_ROOM_TYPES = "cm_external_room_types"
EXTERNAL_RATE_PLANS = "cm_external_rate_plans"
MAPPINGS = "cm_mappings"
SYNC_JOBS = "cm_sync_jobs"
SYNC_EVENTS = "cm_sync_events"
PUSH_RECEIPTS = "cm_push_receipts"
CHANGE_RECORDS = "cm_change_records"
SYNC_SNAPSHOTS = "cm_sync_snapshots"
IMPORT_BATCHES = "cm_import_batches"
IMPORTED_RESERVATIONS = "cm_imported_reservations"
RECONCILIATION_ISSUES = "cm_reconciliation_issues"
INTEGRATION_AUDIT = "cm_integration_audit"

_NO_ID = {"_id": 0}


def rate_snapshot_key(room_code: str, rate_code: str, currency: str) -> str:
    return hashlib.sha256(json.dumps([room_code, rate_code, currency]).encode()).hexdigest()


class ChannelManagerRepository:
    """MongoDB repository with tenant-scoped queries for all CM entities."""

    # ─── Connector Account ─────────────────────────────────────────────

    async def get_connector(self, tenant_id: str, connector_id: str) -> dict | None:
        return await db[CONNECTORS].find_one(
            {"tenant_id": tenant_id, "id": connector_id},
            _NO_ID,
        )

    async def get_connectors_by_tenant(self, tenant_id: str, status: str | None = None) -> list[dict]:
        q = {"tenant_id": tenant_id}
        if status:
            q["status"] = status
        return await db[CONNECTORS].find(q, _NO_ID).to_list(100)

    async def get_active_connectors(self, tenant_id: str, property_id: str) -> list[dict]:
        return (
            await db[CONNECTORS]
            .find(
                {"tenant_id": tenant_id, "property_id": property_id, "status": "active"},
                _NO_ID,
            )
            .to_list(10)
        )

    async def upsert_connector(self, doc: dict) -> None:
        doc["updated_at"] = datetime.now(UTC).isoformat()
        await db[CONNECTORS].replace_one(
            {"tenant_id": doc["tenant_id"], "id": doc["id"]},
            doc,
            upsert=True,
        )

    async def delete_connector(self, tenant_id: str, connector_id: str) -> bool:
        r = await db[CONNECTORS].delete_one({"tenant_id": tenant_id, "id": connector_id})
        return r.deleted_count > 0

    # ─── Mapping Rules ─────────────────────────────────────────────────

    async def get_mappings(self, tenant_id: str, connector_id: str, entity_type: str | None = None) -> list[dict]:
        q: dict[str, Any] = {"tenant_id": tenant_id, "connector_id": connector_id}
        if entity_type:
            q["entity_type"] = entity_type
        return await db[MAPPINGS].find(q, _NO_ID).to_list(500)

    async def get_active_mappings(self, tenant_id: str, connector_id: str, entity_type: str) -> list[dict]:
        return (
            await db[MAPPINGS]
            .find(
                {"tenant_id": tenant_id, "connector_id": connector_id, "entity_type": entity_type, "status": "active"},
                _NO_ID,
            )
            .to_list(500)
        )

    async def get_mapping(self, tenant_id: str, mapping_id: str) -> dict | None:
        return await db[MAPPINGS].find_one({"tenant_id": tenant_id, "id": mapping_id}, _NO_ID)

    async def upsert_mapping(self, doc: dict) -> None:
        doc["updated_at"] = datetime.now(UTC).isoformat()
        await db[MAPPINGS].replace_one(
            {"tenant_id": doc["tenant_id"], "id": doc["id"]},
            doc,
            upsert=True,
        )

    async def delete_mapping(self, tenant_id: str, mapping_id: str) -> bool:
        r = await db[MAPPINGS].delete_one({"tenant_id": tenant_id, "id": mapping_id})
        return r.deleted_count > 0

    async def find_duplicate_mappings(
        self,
        tenant_id: str,
        connector_id: str,
        entity_type: str,
        pms_entity_id: str,
        external_entity_id: str,
        exclude_mapping_id: str | None = None,
    ) -> list[dict]:
        q: dict[str, Any] = {
            "tenant_id": tenant_id,
            "connector_id": connector_id,
            "entity_type": entity_type,
            "$or": [
                {"pms_entity_id": pms_entity_id},
                {"external_entity_id": external_entity_id},
            ],
        }
        if exclude_mapping_id:
            q["id"] = {"$ne": exclude_mapping_id}
        return await db[MAPPINGS].find(q, _NO_ID).to_list(50)

    async def count_mappings_by_type(
        self,
        tenant_id: str,
        connector_id: str,
    ) -> dict[str, dict[str, int]]:
        pipeline = [
            {"$match": {"tenant_id": tenant_id, "connector_id": connector_id}},
            {
                "$group": {
                    "_id": {"entity_type": "$entity_type", "status": "$status"},
                    "count": {"$sum": 1},
                }
            },
        ]
        result: dict[str, dict[str, int]] = {}
        async for doc in db[MAPPINGS].aggregate(pipeline):
            et = doc["_id"]["entity_type"]
            st = doc["_id"]["status"]
            if et not in result:
                result[et] = {}
            result[et][st] = doc["count"]
        return result

    async def get_mappings_by_validation_status(
        self,
        tenant_id: str,
        connector_id: str,
        validation_status: str,
    ) -> list[dict]:
        return (
            await db[MAPPINGS]
            .find(
                {"tenant_id": tenant_id, "connector_id": connector_id, "validation_status": validation_status},
                _NO_ID,
            )
            .to_list(500)
        )

    async def bulk_update_mapping_validation(
        self,
        tenant_id: str,
        mapping_ids: list[str],
        updates: dict,
    ) -> None:
        if mapping_ids:
            updates["updated_at"] = datetime.now(UTC).isoformat()
            await db[MAPPINGS].update_many(
                {"tenant_id": tenant_id, "id": {"$in": mapping_ids}},
                {"$set": updates},
            )

    # ─── Sync Jobs ─────────────────────────────────────────────────────

    async def create_sync_job(self, doc: dict) -> None:
        await db[SYNC_JOBS].insert_one(doc)

    async def update_sync_job(self, job_id: str, updates: dict) -> None:
        updates["updated_at"] = datetime.now(UTC).isoformat()
        await db[SYNC_JOBS].update_one({"id": job_id}, {"$set": updates})

    async def claim_sync_retry(self, tenant_id: str, job_id: str, retry_count: int) -> bool:
        now = datetime.now(UTC).isoformat()
        result = await db[SYNC_JOBS].update_one(
            {"id": job_id, "tenant_id": tenant_id, "status": {"$in": ["failed", "manual_review"]},
             "retry_count": retry_count if retry_count else {"$in": [0, None]}},
            {"$set": {"status": "retrying", "updated_at": now}, "$inc": {"retry_count": 1}},
        )
        return result.matched_count == 1

    async def get_sync_jobs(self, tenant_id: str, connector_id: str | None = None, limit: int = 50) -> list[dict]:
        q: dict[str, Any] = {"tenant_id": tenant_id}
        if connector_id:
            q["connector_id"] = connector_id
        return await db[SYNC_JOBS].find(q, _NO_ID).sort("created_at", -1).to_list(limit)

    async def get_sync_job(self, job_id: str) -> dict | None:
        return await db[SYNC_JOBS].find_one({"id": job_id}, _NO_ID)

    # ─── Sync Events ───────────────────────────────────────────────────

    async def create_sync_event(self, doc: dict) -> None:
        await db[SYNC_EVENTS].insert_one(doc)

    async def create_sync_events_batch(self, docs: list[dict]) -> None:
        if docs:
            await db[SYNC_EVENTS].insert_many(docs)

    async def update_sync_event(self, event_id: str, updates: dict) -> None:
        await db[SYNC_EVENTS].update_one({"id": event_id}, {"$set": updates})

    async def get_sync_events(self, job_id: str, limit: int = 200, *, tenant_id: str | None = None) -> list[dict]:
        query = {"job_id": job_id}
        if tenant_id is not None:
            query["tenant_id"] = tenant_id
        return await db[SYNC_EVENTS].find(query, _NO_ID).to_list(limit)

    async def get_sync_events_by_status(self, job_id: str, status: str) -> list[dict]:
        return await db[SYNC_EVENTS].find({"job_id": job_id, "status": status}, _NO_ID).to_list(500)

    async def update_sync_events_batch(self, event_ids: list[str], updates: dict) -> None:
        if event_ids:
            updates["updated_at"] = datetime.now(UTC).isoformat()
            await db[SYNC_EVENTS].update_many({"id": {"$in": event_ids}}, {"$set": updates})

    # ─── Change Records ─────────────────────────────────────────────────

    async def create_change_records(self, docs: list[dict]) -> None:
        if docs:
            await db[CHANGE_RECORDS].insert_many(docs)

    async def get_pending_changes(self, tenant_id: str, connector_id: str, limit: int = 1000) -> list[dict]:
        return (
            await db[CHANGE_RECORDS]
            .find(
                {"tenant_id": tenant_id, "connector_id": connector_id, "is_coalesced": False},
                _NO_ID,
            )
            .sort("created_at", 1)
            .to_list(limit)
        )

    async def mark_changes_coalesced(self, change_ids: list[str], event_id: str) -> None:
        if change_ids:
            await db[CHANGE_RECORDS].update_many(
                {"id": {"$in": change_ids}},
                {"$set": {"is_coalesced": True, "coalesced_into": event_id}},
            )

    # ─── Sync Snapshots (last synced state for delta detection) ─────────

    async def get_sync_snapshot(self, tenant_id: str, connector_id: str, room_type_id: str, date: str) -> dict | None:
        return await db[SYNC_SNAPSHOTS].find_one(
            {"tenant_id": tenant_id, "connector_id": connector_id, "room_type_id": room_type_id, "date": date},
            _NO_ID,
        )

    async def upsert_sync_snapshot(self, doc: dict) -> None:
        await db[SYNC_SNAPSHOTS].update_one(
            {"tenant_id": doc["tenant_id"], "connector_id": doc["connector_id"], "room_type_id": doc["room_type_id"], "date": doc["date"]},
            {"$set": doc},
            upsert=True,
        )

    async def upsert_sync_snapshots_batch(self, docs: list[dict]) -> None:
        for doc in docs:
            await self.upsert_sync_snapshot(doc)

    # ─── Manual Review Queue ────────────────────────────────────────────

    async def get_manual_review_jobs(self, tenant_id: str, connector_id: str | None = None, limit: int = 50) -> list[dict]:
        q: dict[str, Any] = {"tenant_id": tenant_id, "status": "manual_review"}
        if connector_id:
            q["connector_id"] = connector_id
        return await db[SYNC_JOBS].find(q, _NO_ID).sort("created_at", -1).to_list(limit)

    async def get_failed_events_for_job(self, job_id: str) -> list[dict]:
        return (
            await db[SYNC_EVENTS]
            .find(
                {"job_id": job_id, "status": {"$in": ["failed", "manual_review"]}},
                _NO_ID,
            )
            .to_list(200)
        )

    # ─── Push Receipts ─────────────────────────────────────────────────

    async def create_push_receipt(self, doc: dict) -> None:
        await db[PUSH_RECEIPTS].insert_one(doc)

    # ─── Import Batches ────────────────────────────────────────────────

    async def create_import_batch(self, doc: dict) -> None:
        await db[IMPORT_BATCHES].insert_one(doc)

    async def update_import_batch(self, batch_id: str, updates: dict) -> None:
        await db[IMPORT_BATCHES].update_one({"id": batch_id}, {"$set": updates})

    async def get_import_batches(self, tenant_id: str, connector_id: str | None = None, limit: int = 50) -> list[dict]:
        q: dict[str, Any] = {"tenant_id": tenant_id}
        if connector_id:
            q["connector_id"] = connector_id
        return await db[IMPORT_BATCHES].find(q, _NO_ID).sort("started_at", -1).to_list(limit)

    # ─── Imported Reservations ─────────────────────────────────────────

    async def upsert_imported_reservation(self, doc: dict) -> None:
        doc["updated_at"] = datetime.now(UTC).isoformat()
        await db[IMPORTED_RESERVATIONS].replace_one(
            {"tenant_id": doc["tenant_id"], "connector_id": doc["connector_id"], "external_reservation_id": doc["external_reservation_id"]},
            doc,
            upsert=True,
        )

    async def update_imported_reservation(self, tenant_id: str, reservation_id: str, updates: dict) -> None:
        updates["updated_at"] = datetime.now(UTC).isoformat()
        await db[IMPORTED_RESERVATIONS].update_one(
            {"tenant_id": tenant_id, "id": reservation_id},
            {"$set": updates},
        )

    async def get_imported_reservation_by_id(self, tenant_id: str, reservation_id: str) -> dict | None:
        return await db[IMPORTED_RESERVATIONS].find_one(
            {"tenant_id": tenant_id, "id": reservation_id},
            _NO_ID,
        )

    async def get_imported_reservation_by_external_id(self, tenant_id: str, connector_id: str, external_id: str) -> dict | None:
        return await db[IMPORTED_RESERVATIONS].find_one(
            {"tenant_id": tenant_id, "connector_id": connector_id, "external_reservation_id": external_id},
            _NO_ID,
        )

    async def get_imported_reservations(
        self,
        tenant_id: str,
        connector_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        q: dict[str, Any] = {"tenant_id": tenant_id}
        if connector_id:
            q["connector_id"] = connector_id
        if status:
            q["import_status"] = status
        return await db[IMPORTED_RESERVATIONS].find(q, _NO_ID).sort("created_at", -1).to_list(limit)

    async def get_reservation_review_queue(
        self,
        tenant_id: str,
        connector_id: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        q: dict[str, Any] = {"tenant_id": tenant_id, "import_status": {"$in": ["review", "conflict", "out_of_order"]}}
        if connector_id:
            q["connector_id"] = connector_id
        return await db[IMPORTED_RESERVATIONS].find(q, _NO_ID).sort("created_at", -1).to_list(limit)

    async def get_imported_reservations_by_batch(self, batch_id: str, limit: int = 500) -> list[dict]:
        return (
            await db[IMPORTED_RESERVATIONS]
            .find(
                {"batch_id": batch_id},
                _NO_ID,
            )
            .sort("created_at", -1)
            .to_list(limit)
        )

    async def count_imported_reservations(self, tenant_id: str, connector_id: str, status: str | None = None) -> int:
        q: dict[str, Any] = {"tenant_id": tenant_id, "connector_id": connector_id}
        if status:
            q["import_status"] = status
        return await db[IMPORTED_RESERVATIONS].count_documents(q)

    async def get_import_batch_by_id(self, tenant_id: str, batch_id: str) -> dict | None:
        return await db[IMPORT_BATCHES].find_one(
            {"tenant_id": tenant_id, "id": batch_id},
            _NO_ID,
        )

    # ─── Reconciliation Issues ─────────────────────────────────────────

    async def create_reconciliation_issue(self, doc: dict) -> None:
        await db[RECONCILIATION_ISSUES].insert_one(doc)

    async def get_reconciliation_issues(
        self,
        tenant_id: str,
        connector_id: str | None = None,
        status: str = "open",
        limit: int = 100,
    ) -> list[dict]:
        q: dict[str, Any] = {"tenant_id": tenant_id, "status": status}
        if connector_id:
            q["connector_id"] = connector_id
        return await db[RECONCILIATION_ISSUES].find(q, _NO_ID).sort("created_at", -1).to_list(limit)

    async def update_reconciliation_issue(self, issue_id: str, updates: dict) -> None:
        await db[RECONCILIATION_ISSUES].update_one({"id": issue_id}, {"$set": updates})

    async def get_reconciliation_issue(self, tenant_id: str, issue_id: str) -> dict | None:
        return await db[RECONCILIATION_ISSUES].find_one(
            {"tenant_id": tenant_id, "id": issue_id},
            _NO_ID,
        )

    async def get_reconciliation_summary(
        self,
        tenant_id: str,
        connector_id: str | None = None,
    ) -> dict[str, Any]:
        """Aggregate issue counts by type and severity."""
        match = {"tenant_id": tenant_id, "status": {"$in": ["open", "investigating", "retrying"]}}
        if connector_id:
            match["connector_id"] = connector_id

        pipeline = [
            {"$match": match},
            {
                "$group": {
                    "_id": {"issue_type": "$issue_type", "severity": "$severity"},
                    "count": {"$sum": 1},
                }
            },
        ]
        by_type: dict[str, int] = {}
        by_severity: dict[str, int] = {}
        total = 0
        async for doc in db[RECONCILIATION_ISSUES].aggregate(pipeline):
            it = doc["_id"]["issue_type"]
            sev = doc["_id"]["severity"]
            cnt = doc["count"]
            by_type[it] = by_type.get(it, 0) + cnt
            by_severity[sev] = by_severity.get(sev, 0) + cnt
            total += cnt
        return {"total_open": total, "by_type": by_type, "by_severity": by_severity}

    # ─── Integration Audit Log ─────────────────────────────────────────

    async def create_audit_log(self, doc: dict) -> None:
        await db[INTEGRATION_AUDIT].insert_one(doc)

    async def get_audit_logs(
        self,
        tenant_id: str,
        connector_id: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        q: dict[str, Any] = {"tenant_id": tenant_id}
        if connector_id:
            q["connector_id"] = connector_id
        return await db[INTEGRATION_AUDIT].find(q, _NO_ID).sort("created_at", -1).to_list(limit)

    # ─── External Properties / Room Types / Rate Plans ─────────────────

    async def upsert_external_property(self, doc: dict) -> None:
        await db[EXTERNAL_PROPERTIES].replace_one(
            {"tenant_id": doc["tenant_id"], "connector_id": doc["connector_id"], "external_id": doc["external_id"]},
            doc,
            upsert=True,
        )

    async def get_external_properties(self, tenant_id: str, connector_id: str) -> list[dict]:
        return (
            await db[EXTERNAL_PROPERTIES]
            .find(
                {"tenant_id": tenant_id, "connector_id": connector_id},
                _NO_ID,
            )
            .to_list(100)
        )

    async def upsert_external_room_type(self, doc: dict) -> None:
        await db[EXTERNAL_ROOM_TYPES].replace_one(
            {"tenant_id": doc["tenant_id"], "connector_id": doc["connector_id"], "external_id": doc["external_id"]},
            doc,
            upsert=True,
        )

    async def get_external_room_types(self, tenant_id: str, connector_id: str) -> list[dict]:
        return (
            await db[EXTERNAL_ROOM_TYPES]
            .find(
                {"tenant_id": tenant_id, "connector_id": connector_id},
                _NO_ID,
            )
            .to_list(500)
        )

    async def upsert_external_rate_plan(self, doc: dict) -> None:
        await db[EXTERNAL_RATE_PLANS].replace_one(
            {"tenant_id": doc["tenant_id"], "connector_id": doc["connector_id"], "external_id": doc["external_id"]},
            doc,
            upsert=True,
        )

    async def get_external_rate_plans(self, tenant_id: str, connector_id: str) -> list[dict]:
        return (
            await db[EXTERNAL_RATE_PLANS]
            .find(
                {"tenant_id": tenant_id, "connector_id": connector_id},
                _NO_ID,
            )
            .to_list(500)
        )

    # ─── Observability Metrics ─────────────────────────────────────────

    async def get_sync_metrics(self, tenant_id: str, connector_id: str) -> dict[str, Any]:
        """Aggregate sync metrics for dashboard display."""
        pipeline = [
            {"$match": {"tenant_id": tenant_id, "connector_id": connector_id}},
            {
                "$group": {
                    "_id": "$status",
                    "count": {"$sum": 1},
                }
            },
        ]
        job_stats = {}
        async for doc in db[SYNC_JOBS].aggregate(pipeline):
            job_stats[doc["_id"]] = doc["count"]

        event_pipeline = [
            {"$match": {"tenant_id": tenant_id, "connector_id": connector_id}},
            {
                "$group": {
                    "_id": "$status",
                    "count": {"$sum": 1},
                }
            },
        ]
        event_stats = {}
        async for doc in db[SYNC_EVENTS].aggregate(event_pipeline):
            event_stats[doc["_id"]] = doc["count"]

        issue_count = await db[RECONCILIATION_ISSUES].count_documents(
            {"tenant_id": tenant_id, "connector_id": connector_id, "status": "open"},
        )

        return {
            "sync_jobs": job_stats,
            "sync_events": event_stats,
            "open_issues": issue_count,
        }

    # ─── Error Queue ───────────────────────────────────────────────────

    async def get_error_queue(
        self,
        tenant_id: str,
        connector_id: str | None = None,
        error_type: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        """Get failed items across sync jobs, imports, and ACK failures."""
        items = []
        # Failed sync jobs
        q_jobs: dict[str, Any] = {"tenant_id": tenant_id, "status": "failed"}
        if connector_id:
            q_jobs["connector_id"] = connector_id
        if not error_type or error_type == "sync_failed":
            async for doc in db[SYNC_JOBS].find(q_jobs, _NO_ID).sort("created_at", -1).limit(limit):
                items.append({**doc, "error_type": "sync_failed"})

        # Failed reservation imports
        q_imports: dict[str, Any] = {"tenant_id": tenant_id, "import_status": "failed"}
        if connector_id:
            q_imports["connector_id"] = connector_id
        if not error_type or error_type == "import_failed":
            async for doc in db[IMPORTED_RESERVATIONS].find(q_imports, _NO_ID).sort("created_at", -1).limit(limit):
                items.append({**doc, "error_type": "import_failed"})

        # ACK failures
        q_ack: dict[str, Any] = {"tenant_id": tenant_id, "ack_status": "ack_failed"}
        if connector_id:
            q_ack["connector_id"] = connector_id
        if not error_type or error_type == "ack_failed":
            async for doc in db[IMPORTED_RESERVATIONS].find(q_ack, _NO_ID).sort("created_at", -1).limit(limit):
                items.append({**doc, "error_type": "ack_failed"})

        items.sort(key=lambda x: x.get("created_at", ""), reverse=True)
        return items[:limit]

    async def get_error_queue_summary(
        self,
        tenant_id: str,
        connector_id: str | None = None,
    ) -> dict[str, int]:
        q_base: dict[str, Any] = {"tenant_id": tenant_id}
        if connector_id:
            q_base["connector_id"] = connector_id
        failed_jobs = await db[SYNC_JOBS].count_documents({**q_base, "status": "failed"})
        failed_imports = await db[IMPORTED_RESERVATIONS].count_documents({**q_base, "import_status": "failed"})
        ack_failed = await db[IMPORTED_RESERVATIONS].count_documents({**q_base, "ack_status": "ack_failed"})
        return {
            "sync_failed": failed_jobs,
            "import_failed": failed_imports,
            "ack_failed": ack_failed,
            "total": failed_jobs + failed_imports + ack_failed,
        }

    # ─── Sync Trend Data (24h) ─────────────────────────────────────────

    async def get_sync_trend_24h(
        self,
        tenant_id: str,
        connector_id: str | None = None,
    ) -> list[dict]:
        """Get hourly sync job counts for last 24h."""
        from datetime import timedelta

        cutoff = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
        q: dict[str, Any] = {"tenant_id": tenant_id, "created_at": {"$gte": cutoff}}
        if connector_id:
            q["connector_id"] = connector_id
        pipeline = [
            {"$match": q},
            {"$addFields": {"hour": {"$substr": ["$created_at", 0, 13]}}},
            {
                "$group": {
                    "_id": {"hour": "$hour", "status": "$status"},
                    "count": {"$sum": 1},
                }
            },
            {"$sort": {"_id.hour": 1}},
        ]
        trend = {}
        async for doc in db[SYNC_JOBS].aggregate(pipeline):
            hour = doc["_id"]["hour"]
            status = doc["_id"]["status"]
            if hour not in trend:
                trend[hour] = {"hour": hour, "succeeded": 0, "failed": 0, "total": 0}
            trend[hour][status] = trend[hour].get(status, 0) + doc["count"]
            trend[hour]["total"] += doc["count"]
        return list(trend.values())

    # ─── Webhook Events ────────────────────────────────────────────────

    async def store_webhook_event(self, doc: dict) -> None:
        await db["cm_webhook_events"].insert_one(doc)

    async def get_webhook_events(
        self,
        tenant_id: str,
        limit: int = 50,
    ) -> list[dict]:
        return (
            await db["cm_webhook_events"]
            .find(
                {"tenant_id": tenant_id},
                _NO_ID,
            )
            .sort("received_at", -1)
            .to_list(limit)
        )

    # ─── Bulk Operations ───────────────────────────────────────────────

    async def bulk_retry_sync_jobs(self, tenant_id: str, job_ids: list[str]) -> int:
        result = await db[SYNC_JOBS].update_many(
            {"tenant_id": tenant_id, "id": {"$in": job_ids}, "status": "failed"},
            {"$set": {"status": "pending", "updated_at": datetime.now(UTC).isoformat()}},
        )
        return result.modified_count

    async def bulk_dismiss_issues(self, tenant_id: str, issue_ids: list[str], reason: str) -> int:
        now = datetime.now(UTC).isoformat()
        result = await db[RECONCILIATION_ISSUES].update_many(
            {"tenant_id": tenant_id, "id": {"$in": issue_ids}, "status": {"$in": ["open", "investigating", "retrying"]}},
            {"$set": {"status": "dismissed", "dismiss_reason": reason, "resolved_at": now, "updated_at": now}},
        )
        return result.modified_count
