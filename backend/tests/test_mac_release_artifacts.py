import importlib.util
import py_compile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("mac_release", ROOT / "deploy/mac-pms/release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


def test_reuses_import_cache_only_for_unchanged_sources(tmp_path):
    previous = tmp_path / "previous"
    staged = tmp_path / "staged"
    previous.mkdir()
    staged.mkdir()
    for name in ("same.py", "changed.py", "removed.py"):
        source = previous / name
        source.write_text("VALUE = 'old'\n")
        py_compile.compile(str(source), doraise=True)

    (staged / "same.py").write_text("VALUE = 'old'\n")
    (staged / "changed.py").write_text("VALUE = 'new'\n")
    changed_cache = Path(importlib.util.cache_from_source(str(staged / "changed.py")))
    removed_cache = Path(importlib.util.cache_from_source(str(staged / "removed.py")))

    assert release.reuse_bytecode(previous, staged, {Path("changed.py")}) == 1
    assert Path(importlib.util.cache_from_source(str(staged / "same.py"))).is_file()
    assert (staged / "same.py").stat().st_mtime_ns == (previous / "same.py").stat().st_mtime_ns
    assert not changed_cache.exists()
    assert not removed_cache.exists()
    spec = importlib.util.spec_from_file_location("changed", staged / "changed.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.VALUE == "new"
