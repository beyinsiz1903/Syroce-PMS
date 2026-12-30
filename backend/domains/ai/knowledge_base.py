import asyncio
import logging
import os
from threading import Lock
from typing import Any

logger = logging.getLogger(__name__)


class KnowledgeBaseService:
    """Hotel documents for the assistant.

    All hotels share one collection, so every read and delete is limited to the
    tenant. Chunks stored before tenant_id was recorded match no hotel.
    """

    def __init__(self):
        self.enabled = False
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            logger.warning("OPENAI_API_KEY not set. Knowledge base disabled.")
            return

        try:
            import chromadb
            from langchain_core.documents import Document
            from langchain_openai import OpenAIEmbeddings
            from langchain_text_splitters import RecursiveCharacterTextSplitter
        except ImportError:
            logger.warning("ChromaDB/Langchain not installed. Knowledge base disabled.")
            return

        self._document_type = Document
        self.embeddings = OpenAIEmbeddings(model="text-embedding-3-small", openai_api_key=api_key)

        # Use persistent storage for Chroma in backend directory
        db_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../../.chroma_db"))
        os.makedirs(db_path, exist_ok=True)

        self.client = chromadb.PersistentClient(path=db_path)

        # We define an embedding function wrapper for Chroma
        class CustomEmbeddingFunction:
            def __init__(self, langchain_embeddings):
                self.embeddings = langchain_embeddings

            def __call__(self, input: list[str]) -> list[list[float]]:
                return self.embeddings.embed_documents(input)

        self.collection = self.client.get_or_create_collection(name="hotel_knowledge", embedding_function=CustomEmbeddingFunction(self.embeddings))
        self.text_splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=100)
        self.enabled = True

    async def add_document(self, tenant_id: str, content: str, source_name: str, doc_type: str = "text") -> int:
        """
        Chunks the document and adds it to the vector database for one hotel.
        Returns the number of chunks added.
        """
        if not self.enabled:
            return 0

        docs = [self._document_type(page_content=content, metadata={"tenant_id": tenant_id, "source": source_name, "type": doc_type})]
        chunks = self.text_splitter.split_documents(docs)

        if not chunks:
            return 0

        # Create unique IDs for chunks
        import uuid

        ids = [str(uuid.uuid4()) for _ in chunks]
        texts = [chunk.page_content for chunk in chunks]
        metadatas = [chunk.metadata for chunk in chunks]

        self.collection.add(ids=ids, documents=texts, metadatas=metadatas)

        return len(chunks)

    async def get_documents(self, tenant_id: str) -> list[dict[str, Any]]:
        """
        Return a summary of the unique documents this hotel stored.
        """
        if not self.enabled:
            return []

        result = self.collection.get(where={"tenant_id": tenant_id}, include=["metadatas"])
        metadatas = result.get("metadatas", [])

        # deduplicate by source
        docs_by_source = {}
        for m in metadatas:
            src = m.get("source", "unknown")
            if src not in docs_by_source:
                docs_by_source[src] = {"source": src, "type": m.get("type", "unknown"), "chunks": 0}
            docs_by_source[src]["chunks"] += 1

        return list(docs_by_source.values())

    async def search(self, tenant_id: str, query: str, top_k: int = 3) -> list[dict[str, Any]]:
        """
        Search this hotel's documents for relevant chunks.
        """
        if not self.enabled:
            return []

        results = self.collection.query(query_texts=[query], n_results=top_k, where={"tenant_id": tenant_id}, include=["documents", "metadatas", "distances"])

        matches = []
        if results and results.get("documents") and len(results["documents"]) > 0:
            docs = results["documents"][0]
            metas = results["metadatas"][0]
            dists = results["distances"][0]

            for doc, meta, dist in zip(docs, metas, dists):
                matches.append({"content": doc, "metadata": meta, "distance": dist})

        return matches

    async def delete_document(self, tenant_id: str, source_name: str) -> bool:
        if not self.enabled:
            return False

        self.collection.delete(where={"$and": [{"tenant_id": tenant_id}, {"source": source_name}]})
        return True


# Singleton
_kb_service_instance = None
_kb_initialization_lock = Lock()


def get_knowledge_base():
    global _kb_service_instance
    with _kb_initialization_lock:
        if _kb_service_instance is None:
            _kb_service_instance = KnowledgeBaseService()
        return _kb_service_instance


async def load_knowledge_base():
    if _kb_service_instance is not None:
        return _kb_service_instance
    return await asyncio.to_thread(get_knowledge_base)
