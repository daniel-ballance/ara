"""Claude Code binary discovery and subscription auth helpers for `claude:` provider.

Discovery order:
1. Explicit `cli_path` / `ARA_CLAUDE_CLI_PATH` setting.
2. An existing user-installed `claude` binary on `PATH` or standard user paths
   (reusing an already signed-in Claude Code installation).
3. Fallback to the Claude Code binary bundled inside `claude-agent-sdk` (pulled
   down automatically when you run `uv sync --extra claude`).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from rich.console import Console

from pydantic_ai.exceptions import UserError

from ara.settings import ClaudeProviderSettings

PROVIDER_NAME = "claude"

_SYSTEM_CLAUDE_PATHS: tuple[Path, ...] = (
    Path.home() / ".local" / "bin" / "claude",
    Path.home() / ".claude" / "local" / "claude",
    Path.home() / ".npm-global" / "bin" / "claude",
    Path("/usr/local/bin/claude"),
)


@dataclass(frozen=True)
class ClaudeBinaryInfo:
    """Resolved Claude Code binary and where it came from."""

    path: Path
    source: str  # "configured" | "system" | "bundled"


def _find_bundled_cli() -> Path | None:
    """Locate the Claude Code binary bundled inside `claude-agent-sdk`, if present.

    SHIM(claude-agent-sdk): Calls private `SubprocessCLITransport._find_bundled_cli(object())`
    to locate `<pkg>/_bundled/claude` without constructing a full transport.
    Remove when: `claude-agent-sdk` exposes a public helper for its bundled CLI path.
    """
    try:
        from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

        found = SubprocessCLITransport._find_bundled_cli(object())  # type: ignore[arg-type]
        return Path(found) if found else None
    except Exception:
        return None


def resolve_claude_binary(cli_path: str | Path | None = None) -> ClaudeBinaryInfo:
    """Resolve the Claude Code binary, preferring an existing system install over bundled."""
    configured = Path(cli_path) if cli_path is not None else ClaudeProviderSettings().cli_path
    if configured is not None:
        expanded = configured.expanduser()
        if not expanded.is_file():
            raise UserError(f"Configured Claude Code binary does not exist: {expanded}")
        return ClaudeBinaryInfo(path=expanded, source="configured")

    # 1. Prefer an existing signed-in system installation of Claude Code.
    if on_path := shutil.which("claude"):
        return ClaudeBinaryInfo(path=Path(on_path), source="system")
    for candidate in _SYSTEM_CLAUDE_PATHS:
        if candidate.is_file():
            return ClaudeBinaryInfo(path=candidate, source="system")

    # 2. Fall back to the Claude Code binary bundled with `claude-agent-sdk`.
    if bundled := _find_bundled_cli():
        return ClaudeBinaryInfo(path=bundled, source="bundled")

    raise UserError(
        "No Claude Code binary found on PATH or bundled in `claude-agent-sdk`. "
        "Install Claude Code or run `uv sync --extra claude`, or set `ARA_CLAUDE_CLI_PATH`."
    )


# Env vars that would cause Claude Code to use metered API keys instead of the
# signed-in Claude subscription.
_API_KEY_ENV_VARS: tuple[str, ...] = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


def subprocess_env() -> dict[str, str]:
    """Build subprocess env for direct `claude` CLI calls (`auth status`, `auth login`).

    Removes Anthropic API key env vars completely so `claude:` strictly uses the
    signed-in Claude subscription (use `anthropic:` for `ANTHROPIC_API_KEY`).
    """
    env = dict(os.environ)
    for var in _API_KEY_ENV_VARS:
        env.pop(var, None)
    return env


def sdk_env() -> dict[str, str]:
    """Build `ClaudeAgentOptions.env` overrides that prevent Claude Code from reading API keys.

    SHIM(claude-agent-sdk): `SubprocessCLITransport` merges `options.env` on top
    of `os.environ` (`{**os.environ, **options.env}`), so omitting keys does not
    strip them—setting them to `""` explicitly masks parent shell API keys.
    Remove when: `ClaudeAgentOptions` supports explicit env-var unsetting/isolation.
    """
    return {var: "" for var in _API_KEY_ENV_VARS}


def is_claude_authenticated(cli_path: str | Path | None = None) -> bool:
    """Best-effort check whether Claude Code currently has a signed-in session."""
    try:
        binary = resolve_claude_binary(cli_path)
    except UserError:
        return False

    try:
        proc = subprocess.run(
            [str(binary.path), "auth", "status"],
            env=subprocess_env(),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False

    if proc.returncode != 0:
        return False
    text = (proc.stdout or proc.stderr or "").strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
            if isinstance(data, dict) and "loggedIn" in data:
                return bool(data["loggedIn"])
        except ValueError:
            pass
    return True


async def login_interactive(
    *,
    cli_path: str | Path | None = None,
    console: Console | None = None,
) -> str:
    """Authenticate Claude Code interactively via `<claude> auth login`."""
    out = console or Console()
    binary = resolve_claude_binary(cli_path)
    out.print(
        f"[bold cyan]Signing in to Claude Code[/bold cyan] "
        f"[dim]({binary.source}: {binary.path})[/dim]"
    )

    proc = await asyncio.create_subprocess_exec(
        str(binary.path),
        "auth",
        "login",
        env=subprocess_env(),
    )
    returncode = await proc.wait()
    if returncode != 0:
        raise UserError(
            f"`{binary.path} auth login` exited with status {returncode}. "
            "Complete authentication in Claude Code and try again."
        )
    return f"Signed in to Claude Code ({binary.source}: {binary.path})."
