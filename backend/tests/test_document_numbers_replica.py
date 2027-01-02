"""Twelve invoices saved at the same moment used to share four numbers."""
import asyncio

import pytest

from core.document_numbers import next_document_number
from tests.test_pos_final_consistency_replica import db  # noqa: F401

pytestmark = pytest.mark.asyncio


async def test_parallel_documents_never_share_a_number(db):  # noqa: F811
    await db.accounting_invoices.insert_many([
        {"id": "a", "tenant_id": "numbers", "invoice_number": "INV-2026-00041"},
        {"id": "b", "tenant_id": "numbers", "invoice_number": "INV-20261112-AB12CD34"},
        {"id": "c", "tenant_id": "other", "invoice_number": "INV-2026-00900"},
    ])
    numbers = await asyncio.gather(*[next_document_number(db, "numbers", "accounting_invoices", "invoice_number") for _ in range(20)])
    assert sorted(numbers) == list(range(42, 62))
    assert await next_document_number(db, "other", "accounting_invoices", "invoice_number") == 901
    assert await next_document_number(db, "numbers", "folios", "folio_number") == 1
