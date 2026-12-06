"""Clean-context lifespan task runner for `ara-core` extensions (TLA+ `ExtensionReload`)."""

from __future__ import annotations

import asyncio
import contextvars
from typing import Any

from ara.core.plugins.contract import LifespanFactory


class LifespanHandle:
    """Runs an extension's `@ext.lifespan` enter+exit inside one clean-context `asyncio.Task`."""

    def __init__(
        self,
        name: str,
        factory: LifespanFactory,
        host: Any,
        *,
        start_timeout: float = 15.0,
        stop_timeout: float = 15.0,
    ) -> None:
        self.name = name
        self._factory = factory
        self._host = host
        self._start_timeout = start_timeout
        self._stop_timeout = stop_timeout
        self._task: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._stop = asyncio.Event()
        self._startup_error: BaseException | None = None
        self.state: Any = None
        self.started: bool = False

    async def start(self) -> Any:
        """Enter the lifespan in a fresh-context task and return the yielded state."""
        if self.started:
            return self.state

        async def _runner() -> None:
            cm = self._factory(self._host)
            entered = False
            try:
                self.state = await cm.__aenter__()
                entered = True
            except BaseException as exc:
                self._startup_error = exc
                self._ready.set()
                return
            self._ready.set()
            try:
                await self._stop.wait()
            finally:
                if entered:
                    try:
                        await cm.__aexit__(None, None, None)
                    except BaseException:
                        pass

        # Fresh empty Context prevents inheriting command sinks or turn thread IDs.
        self._task = asyncio.create_task(
            _runner(),
            name=f"ara-ext-lifespan-{self.name}",
            context=contextvars.Context(),
        )
        try:
            await asyncio.wait_for(self._ready.wait(), timeout=self._start_timeout)
        except BaseException:
            # Clean up owner task on timeout or caller cancellation so it is never stranded.
            await self.stop()
            raise
        if self._startup_error is not None:
            err = self._startup_error
            await self.stop()
            raise err
        self.started = True
        return self.state

    async def stop(self) -> None:
        """Signal the lifespan task to exit cleanly, cancelling if teardown exceeds timeout."""
        task = self._task
        self._task = None
        self.started = False
        if task is None:
            return
        self._stop.set()
        if task.done():
            return
        cancelled = False
        if not self._ready.is_set():
            # Startup has not yielded yet (`__aenter__` is still in flight); cancel
            # immediately rather than waiting out the full `stop_timeout` before aborting.
            task.cancel()
        else:
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=self._stop_timeout)
                return
            except TimeoutError:
                task.cancel()
            except asyncio.CancelledError:
                cancelled = True
                task.cancel()
        # Drain cancelled lifespan task even across repeated direct Task.cancel() deliveries.
        while not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=2.0)
                break
            except asyncio.CancelledError:
                cancelled = True
                task.cancel()
            except BaseException:
                break
        if cancelled:
            raise asyncio.CancelledError
