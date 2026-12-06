"""Sandboxed Python action handler runtime for model-authored A2UI surfaces.

Executes surface-scoped `handle_action(action, state, context)` handlers inside
Pydantic Monty (`pydantic_monty.AsyncMonty`) with zero filesystem, network, OS,
or external-call access (`max_suspensions=0`), so interactive Canvas surfaces
(quizzes, calculators, filters, validators, state machines) can run deterministic
code — or code + follow-up agent prompt — without burning LLM turns or requiring
workspace `/trust`.
"""

from __future__ import annotations

import ast
import asyncio
import copy
from typing import Any

from pydantic import BaseModel
from pydantic_core import to_jsonable_python

MAX_HANDLER_CODE_BYTES = 32 * 1024
MAX_HANDLER_PROMPT_CHARS = 4_000
MAX_HANDLER_MESSAGE_CHARS = 400
DEFAULT_TIMEOUT_SECS = 1.5
DEFAULT_MAX_MEMORY_BYTES = 16 * 1024 * 1024
DEFAULT_MAX_RECURSION = 200

_ALLOWED_OUTCOME_KEYS = frozenset(
    {
        "data_model",
        "dataModel",
        "components",
        "remove_component_ids",
        "removeComponentIds",
        "title",
        "message",
        "prompt",
    }
)


class SurfaceHandlerError(Exception):
    """Raised when surface `handler_code` fails validation or sandboxed execution."""


class SurfaceHandlerOutcome(BaseModel):
    """Normalized return value from a surface's `handle_action(action, state, context)`."""

    handled: bool = True
    data_model: dict[str, Any] | None = None
    components: list[dict[str, Any]] | None = None
    remove_component_ids: list[str] | None = None
    title: str | None = None
    message: str | None = None
    prompt: str | None = None

    @property
    def has_state_mutation(self) -> bool:
        return (
            self.data_model is not None
            or self.components is not None
            or self.remove_component_ids is not None
            or self.title is not None
        )


def validate_handler_code(code: str) -> str:
    """Validate surface `handler_code` syntax and `handle_action` signature upfront."""
    if not isinstance(code, str) or not code.strip():
        raise SurfaceHandlerError("`handler_code` must be a non-empty Python source string.")
    encoded = code.encode("utf-8")
    if len(encoded) > MAX_HANDLER_CODE_BYTES:
        raise SurfaceHandlerError(
            f"`handler_code` ({len(encoded)} bytes) exceeds maximum ({MAX_HANDLER_CODE_BYTES} bytes)."
        )
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        loc = f"line {exc.lineno}" if exc.lineno else "syntax"
        raise SurfaceHandlerError(f"Invalid Python syntax in `handler_code` ({loc}): {exc.msg}") from exc

    handler_node: ast.FunctionDef | ast.AsyncFunctionDef | None = None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "handle_action":
            handler_node = node
            break

    if handler_node is None:
        raise SurfaceHandlerError(
            "`handler_code` must define a top-level `def handle_action(action, state, context):` function."
        )
    if isinstance(handler_node, ast.AsyncFunctionDef):
        raise SurfaceHandlerError(
            "`handle_action` must be a synchronous `def handle_action(action, state, context):` function (not `async def`)."
        )
    args = handler_node.args
    total_positional = len(args.posonlyargs) + len(args.args)
    min_positional = total_positional - len(args.defaults)
    has_varargs = args.vararg is not None
    if min_positional > 3 or (not has_varargs and total_positional < 3):
        raise SurfaceHandlerError(
            "`handle_action` must accept 3 positional arguments: `def handle_action(action, state, context):`."
        )
    return code


def _normalize_outcome(raw: Any) -> SurfaceHandlerOutcome:
    if raw is None:
        return SurfaceHandlerOutcome(handled=False)
    if not isinstance(raw, dict):
        raise SurfaceHandlerError(
            f"`handle_action` must return a dict or None, got {type(raw).__name__}."
        )
    unknown = set(raw.keys()) - _ALLOWED_OUTCOME_KEYS
    if unknown:
        raise SurfaceHandlerError(
            f"`handle_action` returned unsupported key(s): {', '.join(sorted(unknown))}. "
            f"Allowed keys: data_model, components, remove_component_ids, title, message, prompt."
        )

    data_model = raw.get("data_model") if "data_model" in raw else raw.get("dataModel")
    if data_model is not None and not isinstance(data_model, dict):
        raise SurfaceHandlerError("`data_model` returned by `handle_action` must be a dict.")

    components = raw.get("components")
    if components is not None and (
        not isinstance(components, list) or not all(isinstance(c, dict) for c in components)
    ):
        raise SurfaceHandlerError("`components` returned by `handle_action` must be a list of component dicts.")

    remove_ids = (
        raw.get("remove_component_ids")
        if "remove_component_ids" in raw
        else raw.get("removeComponentIds")
    )
    if remove_ids is not None and (
        not isinstance(remove_ids, list) or not all(isinstance(x, str) for x in remove_ids)
    ):
        raise SurfaceHandlerError("`remove_component_ids` returned by `handle_action` must be a list of strings.")

    title = raw.get("title")
    if title is not None and not isinstance(title, str):
        raise SurfaceHandlerError("`title` returned by `handle_action` must be a string.")

    message = raw.get("message")
    if message is not None:
        if not isinstance(message, str):
            raise SurfaceHandlerError("`message` returned by `handle_action` must be a string.")
        message = message.strip()[:MAX_HANDLER_MESSAGE_CHARS] or None

    prompt = raw.get("prompt")
    if prompt is not None:
        if not isinstance(prompt, str):
            raise SurfaceHandlerError("`prompt` returned by `handle_action` must be a string.")
        prompt = prompt.strip()[:MAX_HANDLER_PROMPT_CHARS] or None

    return SurfaceHandlerOutcome(
        handled=True,
        data_model=to_jsonable_python(data_model) if data_model is not None else None,
        components=to_jsonable_python(components) if components is not None else None,
        remove_component_ids=list(remove_ids) if remove_ids is not None else None,
        title=title,
        message=message,
        prompt=prompt,
    )


class SurfaceHandlerRunner:
    """Lazy, bounded `pydantic_monty.AsyncMonty` runner for surface action handlers."""

    def __init__(
        self,
        *,
        timeout_secs: float = DEFAULT_TIMEOUT_SECS,
        max_memory_bytes: int = DEFAULT_MAX_MEMORY_BYTES,
        max_recursion_depth: int = DEFAULT_MAX_RECURSION,
        max_processes: int = 2,
    ) -> None:
        self._timeout_secs = timeout_secs
        self._max_memory_bytes = max_memory_bytes
        self._max_recursion_depth = max_recursion_depth
        self._max_processes = max_processes
        self._pool: Any = None
        self._lock = asyncio.Lock()
        self._closed = False

    async def _get_pool(self) -> Any:
        async with self._lock:
            if self._closed:
                raise SurfaceHandlerError("Surface handler runner is closed.")
            if self._pool is None:
                import pydantic_monty

                pool = pydantic_monty.AsyncMonty(
                    min_processes=0,
                    max_processes=self._max_processes,
                )
                await pool.__aenter__()
                self._pool = pool
            return self._pool

    async def execute(
        self,
        code: str,
        *,
        action: str,
        state: dict[str, Any],
        context: dict[str, Any],
    ) -> SurfaceHandlerOutcome:
        """Execute `handle_action(action, state, context)` inside a pure-Python Monty sandbox."""
        validate_handler_code(code)
        pool = await self._get_pool()
        script = f"{code}\n\nhandle_action(__ara_action, __ara_state, __ara_context)\n"
        limits: dict[str, Any] = {
            "max_feed_duration_secs": self._timeout_secs,
            "max_turn_duration_secs": self._timeout_secs,
            "max_memory": self._max_memory_bytes,
            "max_recursion_depth": self._max_recursion_depth,
            "max_suspensions": 0,
        }
        safe_inputs = {
            "__ara_action": str(action),
            "__ara_state": copy.deepcopy(to_jsonable_python(state)),
            "__ara_context": copy.deepcopy(to_jsonable_python(context)),
        }
        try:
            async with pool.checkout(limits=limits) as sess:
                raw = await sess.feed_run(script, inputs=safe_inputs, skip_type_check=True)
        except TimeoutError as exc:
            raise SurfaceHandlerError(
                f"Surface action handler timed out after {self._timeout_secs:g}s."
            ) from exc
        except Exception as exc:
            raise SurfaceHandlerError(f"Surface action handler failed: {exc}") from exc

        return _normalize_outcome(raw)

    async def execute_pure_function(
        self,
        code: str,
        *,
        fn_name: str,
        arg_values: dict[str, Any],
    ) -> Any:
        """Execute a pure synchronous Python function inside the bounded Monty sandbox (`max_suspensions=0`)."""
        pool = await self._get_pool()
        ordered_names = list(arg_values.keys())
        call_args = ", ".join(ordered_names)
        script = f"{code}\n\n{fn_name}({call_args})\n"
        limits: dict[str, Any] = {
            "max_feed_duration_secs": self._timeout_secs,
            "max_turn_duration_secs": self._timeout_secs,
            "max_memory": self._max_memory_bytes,
            "max_recursion_depth": self._max_recursion_depth,
            "max_suspensions": 0,
        }
        safe_inputs = {k: copy.deepcopy(to_jsonable_python(v)) for k, v in arg_values.items()}
        try:
            async with pool.checkout(limits=limits) as sess:
                raw = await sess.feed_run(script, inputs=safe_inputs, skip_type_check=True)
        except TimeoutError as exc:
            raise SurfaceHandlerError(
                f"Sandboxed `{fn_name}` timed out after {self._timeout_secs:g}s."
            ) from exc
        except Exception as exc:
            raise SurfaceHandlerError(f"Sandboxed `{fn_name}` failed: {exc}") from exc
        return to_jsonable_python(raw)

    async def aclose(self) -> None:
        async with self._lock:
            self._closed = True
            pool = self._pool
            self._pool = None
        if pool is not None:
            try:
                await pool.__aexit__(None, None, None)
            except Exception:
                pass
