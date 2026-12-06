"""Thin AG-UI 1.0 client transports for `ara-tui`.

  - `InProcessAGUITransport`: embeds `ara.core.AraRuntime` directly in-process.
  - `HttpAGUITransport`: connects over `httpx2` SSE to `ara serve` (or any AG-UI 1.0 server).
"""

from ara.tui.transport.http import HttpAGUITransport
from ara.tui.transport.local import InProcessAGUITransport
from ara.tui.transport.protocol import AGUITransport, UnsubscribeFn
from ara.tui.transport.sse import _RemoteHistoryRecorder, iter_sse_events

__all__ = [
    "AGUITransport",
    "HttpAGUITransport",
    "InProcessAGUITransport",
    "UnsubscribeFn",
    "_RemoteHistoryRecorder",
    "iter_sse_events",
]
