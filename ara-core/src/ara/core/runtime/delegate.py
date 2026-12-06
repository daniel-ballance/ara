"""Typed one-line forwarding from `AraRuntime` to its composed collaborators.

`enqueue_prompt = delegate("_queue", PromptQueue.enqueue_prompt)` makes
`runtime.enqueue_prompt(...)` return `runtime._queue.enqueue_prompt(...)` with the
collaborator method's exact signature for type checkers and IDEs.

`delegate` is a *non-data* descriptor, so `monkeypatch.setattr(runtime, name, fake)`
still overrides it per instance; collaborators therefore call patchable seams through
the runtime (`rt._produce_turn(...)`) rather than on themselves.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Concatenate, Generic, ParamSpec, TypeVar, overload

P = ParamSpec("P")
R = TypeVar("R")


class delegate(Generic[P, R]):  # noqa: N801 - reads like a decorator/field helper
    """Expose `getattr(runtime, collaborator).<method>` as a bound method on the runtime."""

    def __init__(self, collaborator: str, method: Callable[Concatenate[Any, P], R]) -> None:
        self._collaborator = collaborator
        self._method = method.__name__
        self.__name__ = method.__name__
        self.__doc__ = method.__doc__

    def __set_name__(self, owner: type, name: str) -> None:
        self.__name__ = name

    @overload
    def __get__(self, obj: None, objtype: type | None = None) -> delegate[P, R]: ...

    @overload
    def __get__(self, obj: object, objtype: type | None = None) -> Callable[P, R]: ...

    def __get__(self, obj: object | None, objtype: type | None = None) -> Any:
        if obj is None:
            return self
        return getattr(getattr(obj, self._collaborator), self._method)

    def __repr__(self) -> str:
        return f"delegate({self._collaborator!r}, {self._method!r})"
