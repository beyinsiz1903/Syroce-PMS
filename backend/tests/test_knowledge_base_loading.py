import asyncio
import builtins
import importlib.util
import threading
from pathlib import Path

import pytest

from domains.ai import knowledge_base


def test_unconfigured_knowledge_base_does_not_load_optional_packages(monkeypatch):
    source = Path(__file__).resolve().parents[1] / "domains/ai/knowledge_base.py"
    spec = importlib.util.spec_from_file_location("knowledge_base_probe", source)
    module = importlib.util.module_from_spec(spec)
    import_dependency = builtins.__import__

    def import_without_providers(name, *args, **kwargs):
        assert name.split(".")[0] not in {"chromadb", "langchain_core", "langchain_openai", "langchain_text_splitters"}
        return import_dependency(name, *args, **kwargs)

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(builtins, "__import__", import_without_providers)
    spec.loader.exec_module(module)
    assert not module.get_knowledge_base().enabled


@pytest.mark.asyncio
async def test_first_knowledge_requests_share_initialization_off_the_event_loop(monkeypatch):
    initialized = []
    service = object()

    def initialize():
        initialized.append(threading.get_ident())
        return service

    monkeypatch.setattr(knowledge_base, "_kb_service_instance", None)
    monkeypatch.setattr(knowledge_base, "KnowledgeBaseService", initialize)

    one, two = await asyncio.gather(knowledge_base.load_knowledge_base(), knowledge_base.load_knowledge_base())

    assert one is service and two is service
    assert len(initialized) == 1
    assert initialized[0] != threading.get_ident()
