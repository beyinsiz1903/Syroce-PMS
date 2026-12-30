"""One hotel's documents never reach another hotel."""

from types import SimpleNamespace

import pytest

from domains.ai.knowledge_base import KnowledgeBaseService
from domains.ai.router import knowledge


def _matches(metadata, where):
    if "$and" in where:
        return all(_matches(metadata, part) for part in where["$and"])
    return all(metadata.get(key) == value for key, value in where.items())


class _Collection:
    """In-memory stand-in for the vector store: same calls, same ``where`` rules.

    An unfiltered call returns every hotel's rows, as the real store does, so
    a dropped tenant filter fails these tests.
    """

    def __init__(self):
        self.rows = []

    def add(self, ids, documents, metadatas):
        self.rows += list(zip(ids, documents, metadatas, strict=True))

    def _find(self, where):
        return [row for row in self.rows if _matches(row[2], where or {})]

    def get(self, where=None, include=None):
        rows = self._find(where)
        return {"ids": [row[0] for row in rows], "metadatas": [row[2] for row in rows]}

    def query(self, query_texts, n_results, where=None, include=None):
        rows = self._find(where)[:n_results]
        return {
            "ids": [[row[0] for row in rows]],
            "documents": [[row[1] for row in rows]],
            "metadatas": [[row[2] for row in rows]],
            "distances": [[0.0 for _ in rows]],
        }

    def delete(self, where):
        gone = {row[0] for row in self._find(where)}
        self.rows = [row for row in self.rows if row[0] not in gone]


@pytest.fixture
def kb():
    service = object.__new__(KnowledgeBaseService)
    service._document_type = lambda page_content, metadata: SimpleNamespace(page_content=page_content, metadata=metadata)
    service.text_splitter = SimpleNamespace(split_documents=lambda documents: documents)
    service.collection = _Collection()
    service.enabled = True
    return service


@pytest.mark.asyncio
async def test_search_list_and_delete_stay_within_the_hotel(kb):
    await kb.add_document("a", "Evcil hayvan kabul edilmez", "kurallar.txt")
    await kb.add_document("b", "Evcil hayvan ücretsizdir", "kurallar.txt")

    assert [match["content"] for match in await kb.search("a", "evcil hayvan")] == ["Evcil hayvan kabul edilmez"]
    assert await kb.search("c", "evcil hayvan") == []
    assert [doc["chunks"] for doc in await kb.get_documents("a")] == [1]
    assert await kb.get_documents("c") == []

    await kb.delete_document("a", "kurallar.txt")
    assert await kb.get_documents("a") == []
    assert [match["content"] for match in await kb.search("b", "evcil hayvan")] == ["Evcil hayvan ücretsizdir"]


@pytest.mark.asyncio
async def test_document_without_a_recorded_hotel_is_shown_to_nobody(kb):
    kb.collection.add(ids=["old"], documents=["Eski belge"], metadatas=[{"source": "eski.txt", "type": "text"}])
    assert await kb.search("a", "eski") == [] and await kb.get_documents("a") == []


@pytest.mark.asyncio
async def test_endpoints_use_the_signed_in_hotel(kb, monkeypatch):
    async def load():
        return kb

    monkeypatch.setattr(knowledge, "load_knowledge_base", load)
    await kb.add_document("b", "B belgesi", "b.txt")
    user = SimpleNamespace(tenant_id="a")
    assert await knowledge.list_documents(user) == {"documents": []}
    await knowledge.delete_document("b.txt", user)
    assert len(await kb.get_documents("b")) == 1
