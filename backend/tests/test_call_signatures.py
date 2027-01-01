"""Calls between our own functions must fit the callee's signature.

A call with a missing or misnamed argument only fails when a user presses the
button, often after the record was already written (adding a spa therapist,
answering an advance request and an accepted e-invoice all did). This walks
every module and binds each statically known call to the real signature.
"""

import ast
import importlib
import inspect
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP = {"tests", "scripts", "seed", "migrations"}
OURS = {p.name.removesuffix(".py") for p in ROOT.iterdir() if p.is_dir() or p.suffix == ".py"}


def _mismatch(fn, call: ast.Call, bound: int) -> str | None:
    if any(isinstance(a, ast.Starred) for a in call.args) or any(k.arg is None for k in call.keywords):
        return None
    # cache_manager.cached() consumes _nocache before the function runs.
    kwargs = {k.arg: None for k in call.keywords if not (k.arg == "_nocache" and hasattr(fn, "__wrapped__"))}
    try:
        inspect.signature(fn).bind(*([None] * (len(call.args) + bound)), **kwargs)
    except TypeError as exc:
        return str(exc)
    except ValueError:
        return None
    return None


def _local_names(node) -> dict:
    """Names bound inside a function; imports of our modules are resolved."""
    names: dict = {a.arg: None for a in ast.walk(node.args) if isinstance(a, ast.arg)}
    for inner in ast.walk(node):
        if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Store):
            names[inner.id] = None
        elif isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and inner is not node:
            names[inner.name] = None
        elif isinstance(inner, ast.ImportFrom) and inner.module and not inner.level:
            for alias in inner.names:
                target = None
                if inner.module.split(".")[0] in OURS:
                    try:
                        target = getattr(importlib.import_module(inner.module), alias.name, None)
                    except Exception:  # optional dependency
                        target = None
                names[alias.asname or alias.name] = target
    return names


def _resolve(func, local: dict, module: dict, owner: str | None):
    """(function, already bound positional arguments) or (None, 0)."""
    if isinstance(func, ast.Name):
        return (local[func.id] if func.id in local else module.get(func.id)), 0
    if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)):
        return None, 0
    name = func.value.id
    if name in ("self", "cls") and isinstance(module.get(owner or ""), type):
        raw = inspect.getattr_static(module[owner], func.attr, None)
        if isinstance(raw, staticmethod):
            return raw.__func__, 0
        if isinstance(raw, classmethod):
            return raw.__func__, 1
        return raw, 1
    base = local[name] if name in local else module.get(name)
    if base is None or isinstance(base, type):
        return None, 0
    home = base.__name__ if inspect.ismodule(base) else type(base).__module__
    return (getattr(base, func.attr, None), 0) if home.split(".")[0] in OURS else (None, 0)


def _check(node, local: dict, module: dict, owner: str | None, where: str, found: list[str]) -> None:
    for child in ast.iter_child_nodes(node):
        scope, klass = local, owner
        if isinstance(child, ast.ClassDef):
            klass = child.name
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            scope = {**local, **_local_names(child)}
        elif isinstance(child, ast.Call):
            fn, bound = _resolve(child.func, local, module, owner)
            if (inspect.isfunction(fn) or inspect.ismethod(fn)) and (fn.__module__ or "").split(".")[0] in OURS:
                problem = _mismatch(fn, child, bound)
                if problem:
                    found.append(f"{where}:{child.lineno} {fn.__qualname__}: {problem}")
        _check(child, scope, module, klass, where, found)


def test_every_internal_call_fits_its_target():
    found: list[str] = []
    checked = 0
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT)
        if relative.parts[0] in SKIP or "__pycache__" in relative.parts:
            continue
        name = ".".join(relative.with_suffix("").parts).removesuffix(".__init__")
        try:
            module = importlib.import_module(name)
        except BaseException:  # standalone tools exit or need optional packages
            continue
        checked += 1
        _check(ast.parse(path.read_text(encoding="utf-8")), {}, vars(module), None, str(relative), found)
    assert checked > 500, checked
    assert found == []
