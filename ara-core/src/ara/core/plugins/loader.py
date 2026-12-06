"""Harness-aligned loose module loader, prompt parser, and extension config validation."""

from __future__ import annotations

import hashlib
import inspect
import sys
import threading
import types
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.toolsets import AbstractToolset
from pydantic_core import to_json

from ara.core.plugins.contract import EmptyConfig, Extension, PromptTemplate

_LOAD_LOCKS: dict[str, threading.RLock] = {}
_LOAD_LOCKS_GUARD = threading.Lock()


def _load_lock(module_name: str) -> threading.RLock:
    with _LOAD_LOCKS_GUARD:
        return _LOAD_LOCKS.setdefault(module_name, threading.RLock())


def _module_key(path: Path, code: bytes) -> str:
    digest = hashlib.sha256(str(path.resolve()).encode() + b"\0" + code).hexdigest()[:12]
    return f"_ara_ext_{path.stem}_{digest}"


def load_source_module(path: Path) -> tuple[types.ModuleType, str]:
    """Load a loose Python file using Harness `capability_creation._validate` discipline.

    Registers the module in `sys.modules` under a path+content-hash key so
    `from __future__ import annotations` resolves cleanly for Pydantic models
    and tools, uses `compile(..., dont_inherit=True)`, and rolls back
    `sys.modules` on any `BaseException`.
    """
    code = path.read_bytes()
    content_hash = hashlib.sha256(code).hexdigest()[:16]
    mod_name = _module_key(path, code)
    module = types.ModuleType(mod_name)
    module.__file__ = str(path.resolve())
    compiled = compile(code, str(path), "exec", dont_inherit=True)

    lock = _load_lock(mod_name)
    with lock:
        had_prev = mod_name in sys.modules
        prev = sys.modules.get(mod_name)
        sys.modules[mod_name] = module
        try:
            exec(compiled, module.__dict__)
        except BaseException:
            if sys.modules.get(mod_name) is module:
                if had_prev:
                    sys.modules[mod_name] = prev  # type: ignore[assignment]
                else:
                    sys.modules.pop(mod_name, None)
            raise
    return module, content_hash


def _validate_capability_instance(cap: AbstractCapability[Any]) -> None:
    """Run Harness-aligned static getter validation on a bare `AbstractCapability`."""
    inst = cap.get_instructions()
    if inst is not None:
        items = [inst] if isinstance(inst, str) or callable(inst) else list(inst)
        for item in items:
            if not isinstance(item, str) and not callable(item) and not hasattr(item, "content"):
                raise TypeError(f"Invalid get_instructions() item: {type(item).__name__}")
    ts = cap.get_toolset()
    if ts is not None and not isinstance(ts, AbstractToolset) and not callable(ts):
        raise TypeError(f"get_toolset() returned invalid type {type(ts).__name__}")
    ms = cap.get_model_settings()
    if ms is not None and not callable(ms) and not isinstance(ms, Mapping):
        raise TypeError(f"get_model_settings() returned invalid type {type(ms).__name__}")


def _coerce_extension(obj: Any, *, name: str) -> Extension[Any]:
    """Normalize an exported `Extension`, factory, or bare `AbstractCapability` into an `Extension`."""
    if isinstance(obj, Extension):
        return obj
    if isinstance(obj, AbstractCapability):
        _validate_capability_instance(obj)
        wrapped: Extension[Any] = Extension(
            description=getattr(obj, "description", None) or f"Capability: {type(obj).__name__}"
        )
        wrapped.use(obj)
        return wrapped
    if isinstance(obj, type) and issubclass(obj, AbstractCapability):
        instance = obj()
        return _coerce_extension(instance, name=name)
    if callable(obj):
        return _coerce_extension(obj(), name=name)
    raise TypeError(
        f"Extension {name!r} must export `ext = Extension(...)`, `create_extension()`, "
        f"or an `AbstractCapability` subclass; got {type(obj).__name__}"
    )


def load_extension_from_file(path: Path, *, name: str) -> tuple[Extension[Any], str]:
    """Load and validate an `Extension` exported by a loose Python plugin file."""
    module, content_hash = load_source_module(path)
    try:
        if hasattr(module, "ext"):
            return _coerce_extension(getattr(module, "ext"), name=name), content_hash
        if hasattr(module, "create_extension") and callable(module.create_extension):
            return _coerce_extension(module.create_extension(), name=name), content_hash

        # Fallback: single bare `AbstractCapability` subclass defined in this file.
        caps: list[type[AbstractCapability[Any]]] = []
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if (
                issubclass(obj, AbstractCapability)
                and obj is not AbstractCapability
                and obj.__module__ == module.__name__
            ):
                caps.append(obj)
        if len(caps) == 1:
            return _coerce_extension(caps[0], name=name), content_hash
        if len(caps) > 1:
            names = ", ".join(sorted(c.__name__ for c in caps))
            raise ValueError(f"Expected one AbstractCapability subclass or `ext`, found: {names}")
        raise ValueError(
            "Module must define `ext = Extension(...)`, `create_extension()`, "
            "or a single `AbstractCapability` subclass"
        )
    except BaseException:
        # Roll back module registration if validation/coercion fails.
        if sys.modules.get(module.__name__) is module:
            sys.modules.pop(module.__name__, None)
        raise


_load_extension_from_file = load_extension_from_file


def _load_prompt_template(path: Path, *, source: str = "prompt") -> PromptTemplate:
    text = path.read_text(encoding="utf-8").strip()
    description = ""
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            frontmatter, body = parts[1], parts[2].strip()
            for line in frontmatter.splitlines():
                if line.strip().lower().startswith("description:"):
                    description = line.split(":", 1)[1].strip().strip("\"'")
                    break
    if not description:
        first_line = next((ln.strip().lstrip("# ") for ln in body.splitlines() if ln.strip()), "")
        description = first_line[:60]
    return PromptTemplate(name=path.stem, description=description, body=body, source=source)


def _config_fingerprint(raw_cfg: dict[str, Any], ext: Extension[Any]) -> str:
    extra = ""
    if ext._config_fingerprint_fn is not None:
        try:
            extra = ext._config_fingerprint_fn()
        except Exception:
            extra = ""
    payload = to_json(raw_cfg) + b"\0" + extra.encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:16]


def _validate_extension_config(
    ext: Extension[Any], raw_cfg: dict[str, Any]
) -> BaseModel:
    model = ext.config_model or EmptyConfig
    return model.model_validate(raw_cfg)
