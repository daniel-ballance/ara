"""Antigravity CLI (`agy`) discovery and Google account auth helpers for `google-ai:`.

Discovery order:
1. Explicit `cli_path` / `ARA_GOOGLE_AI_CLI_PATH` setting.
2. Existing `agy` binary on `PATH` or standard user paths (`~/.local/bin/agy`, etc.).
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass
from pathlib import Path

from rich.console import Console

from pydantic_ai.exceptions import UserError

from ara.providers._common import strip_env_vars
from ara.settings import GoogleAIProviderSettings

PROVIDER_NAME = "google-ai"

_SYSTEM_AGY_PATHS: tuple[Path, ...] = (
    Path.home() / ".local" / "bin" / "agy",
    Path("/usr/local/bin/agy"),
)


@dataclass(frozen=True)
class AntigravityBinaryInfo:
    """Resolved Antigravity CLI (`agy`) binary and where it came from."""

    path: Path
    source: str  # "configured" | "system"


def resolve_antigravity_binary(cli_path: str | Path | None = None) -> AntigravityBinaryInfo:
    """Resolve the `agy` binary path for `agy acp`."""
    configured = (
        Path(cli_path) if cli_path is not None else GoogleAIProviderSettings().cli_path
    )
    if configured is not None:
        expanded = configured.expanduser()
        if not expanded.is_file():
            raise UserError(f"Configured Antigravity CLI binary does not exist: {expanded}")
        return AntigravityBinaryInfo(path=expanded, source="configured")

    if on_path := shutil.which("agy"):
        return AntigravityBinaryInfo(path=Path(on_path), source="system")
    for candidate in _SYSTEM_AGY_PATHS:
        if candidate.is_file():
            return AntigravityBinaryInfo(path=candidate, source="system")

    raise UserError(
        "Antigravity CLI (`agy`) not found on PATH. Install Google Antigravity CLI "
        "or set `ARA_GOOGLE_AI_CLI_PATH`."
    )


_API_KEY_ENV_VARS: tuple[str, ...] = ("GEMINI_API_KEY", "GOOGLE_API_KEY")


def subprocess_env() -> dict[str, str]:
    """Build subprocess env for `agy acp`, unconditionally stripping Gemini API keys.

    Keeps `google-ai:` strictly authenticated through your Antigravity Google
    account while leaving `GEMINI_API_KEY` / `GOOGLE_API_KEY` untouched in the
    parent Ara process for Pydantic AI's built-in `google:` provider.
    """
    return strip_env_vars(_API_KEY_ENV_VARS)


def has_antigravity_credentials() -> bool:
    """Fast local heuristic check for an installed + signed-in Antigravity CLI.

    SHIM(agy-acp): Checks whether `~/.gemini/antigravity-cli` is non-empty
    because `agy` offers interactive login but no noninteractive auth status command.
    Remove when: `agy` exposes a fast local auth-status check command.
    """
    try:
        resolve_antigravity_binary()
    except UserError:
        return False
    # Check standard Antigravity / Gemini auth state dirs without spawning a slow RPC.
    gemini_dir = Path.home() / ".gemini"
    app_dir = gemini_dir / "antigravity-cli"
    return app_dir.is_dir() and any(app_dir.iterdir())


async def login_interactive(
    *,
    cli_path: str | Path | None = None,
    console: Console | None = None,
) -> str:
    """Authenticate Antigravity interactively via `agy acp --login`."""
    out = console or Console()
    binary = resolve_antigravity_binary(cli_path)
    out.print(
        f"[bold cyan]Signing in to Google Antigravity (ACP)[/bold cyan] "
        f"[dim]({binary.source}: {binary.path})[/dim]"
    )

    proc = await asyncio.create_subprocess_exec(
        str(binary.path),
        "acp",
        "--login",
        env=subprocess_env(),
    )
    returncode = await proc.wait()
    if returncode != 0:
        raise UserError(
            f"`{binary.path} acp --login` exited with status {returncode}. "
            "Complete Google authentication and try again."
        )
    return f"Signed in to Google Antigravity ({binary.source}: {binary.path})."
