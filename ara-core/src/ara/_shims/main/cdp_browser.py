"""Lazy-start YAML-spec adapter for `pydantic_ai_harness.CDPBrowser`.

SHIM(pydantic-ai-harness): `CDPBrowserToolset.__aenter__` eagerly launches a
Chrome subprocess at the start of every agent run even when `defer_loading=True`
and `browser_cdp` is never called—adding startup latency and failing runs on
hosts where Chrome cannot launch.
Remove when: `pydantic_ai_harness.CDPBrowserToolset` launches Chrome lazily on
first `browser_cdp` call (or skips `__aenter__` for unloaded deferred capabilities).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Self

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.tools import RunContext


def build_cdp_browser_type() -> type[AbstractCapability[Any]]:
    """Build a YAML-loadable `CDPBrowser` that starts Chrome lazily on first `browser_cdp` call."""
    from pydantic_ai_harness.cdp_browser import CDPBrowser, CDPBrowserToolset

    class _LazyCDPBrowserToolset(CDPBrowserToolset[Any]):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self._lazy_entered = 0
            self._browser_started = False
            self._start_lock = asyncio.Lock()

        async def for_run(self, ctx: RunContext[Any]) -> _LazyCDPBrowserToolset:
            return _LazyCDPBrowserToolset(
                headless=self.headless,
                chrome_path=self.chrome_path,
                chrome_sandbox=self.chrome_sandbox,
                allowed_methods=tuple(self.allowed_methods),
                policy=self.policy,
                id=self.id,
            )

        async def __aenter__(self) -> Self:
            self._lazy_entered += 1
            return self

        async def _ensure_browser_started(self) -> None:
            if self._browser_started:
                return
            async with self._start_lock:
                if not self._browser_started:
                    await super().__aenter__()
                    self._browser_started = True

        async def browser_cdp(
            self, method: str, params: dict[str, Any] | None = None
        ) -> Any:
            await self._ensure_browser_started()
            return await super().browser_cdp(method, params)

        async def __aexit__(self, *args: object) -> bool | None:
            self._lazy_entered = max(0, self._lazy_entered - 1)
            if self._lazy_entered == 0 and self._browser_started:
                self._browser_started = False
                return await super().__aexit__(*args)
            return None

    @dataclass(init=False)
    class _SpecCDPBrowser(CDPBrowser[Any]):
        @classmethod
        def get_serialization_name(cls) -> str:
            return "CDPBrowser"

        def get_toolset(self) -> _LazyCDPBrowserToolset:
            base = super().get_toolset()
            return _LazyCDPBrowserToolset(
                headless=base.headless,
                chrome_path=base.chrome_path,
                chrome_sandbox=base.chrome_sandbox,
                allowed_methods=tuple(base.allowed_methods),
                policy=base.policy,
                id=base.id,
            )

    return _SpecCDPBrowser
