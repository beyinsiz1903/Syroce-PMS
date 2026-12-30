"""One hotel's documents never reach another hotel."""

from types import SimpleNamespace

import pytest

from domains.ai.knowledge_base import KnowledgeBaseService
from domains.ai.router import knowledge


class _Embedding:
    def __call__(self, input):
        return [[1.0, 0.0, 0.0] for _ in input]

    def name(self):
        return "test"


@pytest.fixture
def kb(tmp_path):
    chromadb = pytest.importorskip("chromadb")
    documents = pytest.importorskip("langchain_core.documents")
    splitters = pytest.importorskip("langchain_text_splitters")
    service = object.__new__(KnowledgeBaseService)
    service._document_type = documents.Document
    service.text_splitter = splitters.RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=100)
    client = chromadb.PersistentClient(path=str(tmp_path))
    service.collection = client.get_or_create_collection(name="hotel_knowledge", embedding_function=_Embedding())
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
