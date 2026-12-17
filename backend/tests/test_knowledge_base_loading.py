import builtins
import importlib.util
from pathlib import Path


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
