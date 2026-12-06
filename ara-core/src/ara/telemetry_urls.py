"""HTTP origins and frontend routes for telemetry configuration."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_PROJECT_ROOT = re.compile(r"/project/[A-Za-z0-9_-]+$")


def http_base_url(url: str) -> str:
    """Accept only an HTTP(S) base without userinfo, query, or fragment."""
    if any(c.isspace() or ord(c) < 32 or 127 <= ord(c) <= 159 for c in url) or any(
        c in url for c in ("\\", "?", "#")
    ):
        raise ValueError("Expected an HTTP(S) base URL without credentials, query, or fragment")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        raise ValueError("Expected an HTTP(S) base URL without credentials, query, or fragment")
    # Accessing port triggers urllib's syntax and range validation.
    if parts.port == 0:
        raise ValueError("Expected a nonzero port")
    return url.rstrip("/")


def http_origin(url: str) -> tuple[str, str | None, int] | None:
    """Compare validated origins, accounting for explicit default ports."""
    try:
        parts = urlsplit(http_base_url(url))
        return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None


def trace_viewer_base(url: str, *, include_trace_route: bool = False) -> str | None:
    """Accept an explicit trace route or a project root on the Laminar frontend."""
    try:
        base = http_base_url(url)
    except ValueError:
        return None
    path = urlsplit(base).path
    if _PROJECT_ROOT.search(path):
        return f"{base}/traces" if include_trace_route else base
    if path in {"/traces", "/shared/traces"} or (path.endswith("/traces") and _PROJECT_ROOT.search(path.removesuffix("/traces"))):
        return base
    return None
