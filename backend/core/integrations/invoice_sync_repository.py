import uuid
from datetime import UTC, datetime

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from core.integrations.errors import IntegrationConflictError
from core.tenant_db import get_db_for_tenant
from models.schemas.invoice_sync import InvoiceSync, InvoiceSyncState


class InvoiceSyncRepository:
    """Repository for managing invoice_sync documents securely."""

    @staticmethod
    async def find_by_business_key(tenant_id: str, invoice_id: str, provider: str, document_kind: str) -> InvoiceSync | None:
        db = get_db_for_tenant(tenant_id)
        doc = await db.invoice_sync.find_one({"tenant_id": tenant_id, "invoice_id": invoice_id, "provider": provider, "document_kind": document_kind})
        if not doc:
            return None
        return InvoiceSync.model_validate(doc)

    @staticmethod
    async def create_prepared(tenant_id: str, sync_model: InvoiceSync) -> tuple[InvoiceSync, bool]:
        """
        Attempts to insert the given sync_model.
        Returns (model, True) if inserted.
        If a duplicate exists, fetches the existing document and returns (existing_model, False).
        Raises IntegrationConflictError if the collision is on a different key.
        """
        db = get_db_for_tenant(tenant_id)
        doc_dict = sync_model.model_dump(by_alias=True, exclude_none=True)

        try:
            await db.invoice_sync.insert_one(doc_dict)
            return sync_model, True
        except DuplicateKeyError as exc:
            # Check if it was our primary business key
            existing = await InvoiceSyncRepository.find_by_business_key(tenant_id, sync_model.invoice_id, sync_model.provider.value, sync_model.document_kind.value)
            if existing:
                return existing, False

            # If we collided on UUID or idempotency key from a different invoice/tenant context
            raise IntegrationConflictError(
                "A conflicting dispatch record already exists with a different business key.",
                provider_code="DUPLICATE_KEY",
            ) from exc

    @staticmethod
    async def compare_and_set_state(
        tenant_id: str, dispatch_id: str, expected_state: InvoiceSyncState, expected_version: int, target_state: InvoiceSyncState, update_fields: dict
    ) -> InvoiceSync | None:
        """
        Atomically transition the state if expected_state and expected_version match.
        Returns the updated document, or None if the condition was not met (conflict or not found).
        """
        db = get_db_for_tenant(tenant_id)
        now = datetime.now(UTC)

        updates = update_fields.copy()
        updates["state"] = target_state.value
        updates["updated_at"] = now

        result = await db.invoice_sync.find_one_and_update(
            {"id": dispatch_id, "tenant_id": tenant_id, "state": expected_state.value, "version": expected_version}, {"$set": updates, "$inc": {"version": 1}}, return_document=ReturnDocument.AFTER
        )
        if not result:
            return None
        return InvoiceSync.model_validate(result)

    @staticmethod
    async def requeue_corrected(record: InvoiceSync) -> InvoiceSync | None:
        """Restart a failed dispatch under a new document UUID, once.

        The business key stays unique, so the same record is reused; the failed
        attempt is kept in ``previous_attempts``. Returns None when another
        request changed the record first.
        """
        db = get_db_for_tenant(record.tenant_id)
        now = datetime.now(UTC)
        fresh = InvoiceSync(
            id=record.id, tenant_id=record.tenant_id, invoice_id=record.invoice_id, provider=record.provider,
            document_kind=record.document_kind, idempotency_key=record.idempotency_key, request_uuid=str(uuid.uuid4()),
            state=InvoiceSyncState.PREPARED, prepared_at=now, created_at=record.created_at, updated_at=now,
        )
        kept = {"id", "tenant_id", "invoice_id", "provider", "document_kind", "idempotency_key", "created_at", "version"}
        result = await db.invoice_sync.find_one_and_update(
            {"id": record.id, "tenant_id": record.tenant_id, "state": record.state.value, "version": record.version},
            {
                "$set": fresh.model_dump(exclude=kept),
                "$inc": {"version": 1},
                "$push": {
                    "previous_attempts": {
                        "request_uuid": record.request_uuid,
                        "state": record.state.value,
                        "provider_document_id": record.provider_document_id,
                        "error": record.last_error_message or record.provider_status_message,
                        "replaced_at": now,
                    }
                },
            },
            return_document=ReturnDocument.AFTER,
        )
        return InvoiceSync.model_validate(result) if result else None

    @staticmethod
    async def get_by_id(tenant_id: str, dispatch_id: str) -> InvoiceSync | None:
        db = get_db_for_tenant(tenant_id)
        doc = await db.invoice_sync.find_one({"id": dispatch_id, "tenant_id": tenant_id})
        if not doc:
            return None
        return InvoiceSync.model_validate(doc)

    @staticmethod
    async def transition_state(
        tenant_id: str,
        dispatch_id: str,
        current_state: InvoiceSyncState,
        target_state: InvoiceSyncState,
        update_fields: dict,
        inc_fields: dict | None = None,
        expected_version: int | None = None,
        lease_owner_id: str | None = None,
    ) -> bool:
        """
        Transitions the state of a dispatch record if it is in the current_state.
        If expected_version and lease_owner_id are provided, it strictly enforces the lease.
        Returns True if successful, False if the record was not found or not in the expected state.
        """
        db = get_db_for_tenant(tenant_id)
        now = datetime.now(UTC)

        updates = update_fields.copy()
        updates["state"] = target_state.value
        updates["updated_at"] = now

        incs = {"version": 1}
        if inc_fields:
            incs.update(inc_fields)

        query = {"id": dispatch_id, "tenant_id": tenant_id, "state": current_state.value}
        if expected_version is not None:
            query["version"] = expected_version
        if lease_owner_id is not None:
            query["lease_owner"] = lease_owner_id
            query["lease_expires_at"] = {"$gt": now}

        result = await db.invoice_sync.update_one(query, {"$set": updates, "$inc": incs})
        return result.modified_count > 0

    @staticmethod
    async def transition_reconciliation_state(
        tenant_id: str,
        dispatch_id: str,
        current_state: InvoiceSyncState,
        expected_version: int,
        worker_id: str,
        target_state: InvoiceSyncState | None,
        update_fields: dict,
        inc_fields: dict | None = None,
    ) -> bool:
        """
        Transitions state and updates fields atomically, STRICTLY enforcing:
        - tenant_id
        - id
        - current_state
        - status_lease_owner == worker_id
        - status_lease_expires_at > now
        - version == expected_version
        """
        db = get_db_for_tenant(tenant_id)
        now = datetime.now(UTC)

        updates = update_fields.copy()
        if target_state:
            updates["state"] = target_state.value
        updates["updated_at"] = now

        incs = {"version": 1}
        if inc_fields:
            incs.update(inc_fields)

        result = await db.invoice_sync.update_one(
            {"id": dispatch_id, "tenant_id": tenant_id, "state": current_state.value, "version": expected_version, "status_lease_owner": worker_id, "status_lease_expires_at": {"$gt": now}},
            {"$set": updates, "$inc": incs},
        )
        return result.modified_count > 0

    @staticmethod
    async def transition_dispatch_state(
        tenant_id: str, dispatch_id: str, expected_version: int, worker_id: str, target_state: InvoiceSyncState | None, update_fields: dict, inc_fields: dict | None = None
    ) -> bool:
        """
        Transitions state and updates fields atomically for dispatch, enforcing:
        - lease_owner == worker_id
        - lease_expires_at > now
        - version == expected_version
        """
        db = get_db_for_tenant(tenant_id)
        now = datetime.now(UTC)

        updates = update_fields.copy()
        if target_state:
            updates["state"] = target_state.value
        updates["updated_at"] = now

        incs = {"version": 1}
        if inc_fields:
            incs.update(inc_fields)

        result = await db.invoice_sync.update_one(
            {"id": dispatch_id, "tenant_id": tenant_id, "version": expected_version, "lease_owner": worker_id, "lease_expires_at": {"$gt": now}}, {"$set": updates, "$inc": incs}
        )
        return result.modified_count > 0
