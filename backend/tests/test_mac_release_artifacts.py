import importlib.util
import json
import py_compile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("mac_release", ROOT / "deploy/mac-pms/release.py")
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


def test_public_content_gateway_replaces_only_the_legacy_marketing_routes():
    old = "private backend\n" + release.LEGACY_GUIDE_HANDLER + "\napp fallback"
    new = release.render_public_content_gateway(old)
    assert new.startswith("private backend\n") and new.endswith("\napp fallback")
    assert "try_files {path}index.html" not in new
    assert 'header @agencyAccountPages X-Robots-Tag "noindex"' in new
    assert "redir @privacyAlias /privacy-policy{?query} 308" in new
    assert "try_files /privacy-policy.html /index.html" in new
    assert release.render_public_content_gateway(new) == new
    with pytest.raises(ValueError, match="installed public pages handler"):
        release.render_public_content_gateway("unrecognized gateway")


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


@pytest.mark.parametrize("web_failure", [False, True])
def test_prepares_candidate_web_while_api_starts(tmp_path, monkeypatch, web_failure):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({
        "state": str(tmp_path), "caddyfile": str(tmp_path / "Caddyfile"),
        "api_a": 18493, "api_b": 18494, "host": "release.test", "python": "python",
        "legacy_label": "test.previous", "label_prefix": "test.release",
        "web_label": "test.gateway", "drain_timeout": 1,
    }))
    controller = release.Release(settings)
    version = "a" * 40
    release.write_json(controller.slot_file("a"), {"label": "test.previous", "revision": "b" * 40})
    build = tmp_path / "build"
    build.mkdir()
    for filename in ("index.html", "home.html"):
        (build / filename).touch()
    events = []

    def archive_or_extract(*arguments):
        if arguments[0] == "git":
            Path(next(arg.split("=", 1)[1] for arg in arguments if arg.startswith("--output="))).touch()
        else:
            (Path(arguments[arguments.index("-C") + 1]) / "backend").mkdir()

    def start(slot, info):
        assert slot == "b" and info["revision"] == version
        assert controller.active == "a" and controller.pending_file.is_file()
        events.append("start")

    def stage_web(_build, _previous, target):
        assert events == ["start"] and controller.active == "a"
        events.append("stage")
        if web_failure:
            raise OSError("web staging failed")
        target.mkdir()

    monkeypatch.setattr(release, "run", archive_or_extract)
    monkeypatch.setattr(release.subprocess, "check_output", lambda *_args, **_kwargs: version + "\n")
    monkeypatch.setattr(release, "service_pid", lambda _label: 123)
    monkeypatch.setattr(release, "port_open", lambda _port: False)
    monkeypatch.setattr(controller, "gateway_reload_confirmed", lambda _pid: True)
    monkeypatch.setattr(controller, "verify_public", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(controller, "ready", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(controller, "established_connections", lambda _port: False)
    monkeypatch.setattr(controller, "start", start)
    monkeypatch.setattr(controller, "stop", lambda slot: events.append(f"stop {slot}"))
    monkeypatch.setattr(release, "stage_web", stage_web)

    if web_failure:
        with pytest.raises(OSError, match="web staging failed"):
            controller.prepare(tmp_path, build, version, compatible_migrations=True)
        assert events == ["start", "stage", "stop b"]
        assert not controller.pending_file.exists()
    else:
        controller.prepare(tmp_path, build, version, compatible_migrations=True)
        assert events == ["start", "stage"]
        assert (tmp_path / "web-b").is_dir()
    assert controller.active == "a"
