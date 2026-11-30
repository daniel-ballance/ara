"""Typer/Click passthrough group and Pax native argv classification/dispatch.

SHIM(click): `PaxPassthroughGroup.invoke()` mutates Click's private
`ctx._protected_args` so unknown value-taking Pax flags like `-m model` or
`-p "hello"` aren't misinterpreted as Typer subcommand names.
Remove when: Click/Typer exposes a public passthrough-group dispatch hook.

SHIM(pydantic-ai-pax): Hand-maintained Pax flag tables and `sys.argv` rewriting
in `exec_pax()` route flags that forbid `--agent` or require Pax's full CLI.
Remove when: Pax exposes a structured programmatic CLI invocation API.
"""

import sys
from typing import Any

import typer
from typer.core import TyperGroup

# PEP 810 (Python 3.15): keep `uv run ara --help`, `list`, and `providers`
# instant by deferring Pax's CLI entrypoint import until needed.
lazy from pydantic_ai_pax.__main__ import main as pax_main

# Pax forbids combining `--agent` with these standalone flags or subcommands.
_PAX_NO_AGENT_FLAGS = frozenset({"--version", "--update", "--web"})
_PAX_SUBCOMMANDS = frozenset({"config", "plugins", "sessions", "update"})
_PAX_VALUE_FLAGS = frozenset(
    {
        "-m",
        "--model",
        "-p",
        "--prompt",
        "--database",
        "--request-limit",
        "--session-id",
        "--port",
        "--token-file",
        "-x",
        "--plugin",
    }
)
# Flags that rely on Pax's full CLI entrypoint (headless runner, worktree
# management, or third-party session import) rather than direct `chat()`.
_PAX_CLI_ONLY_FLAGS = frozenset(
    {"-p", "--prompt", "-w", "--worktree", "--resume-claude", "--resume-codex", "-x", "--plugin"}
)

# Reuse Typer's passthrough settings on the root callback and Pax subcommands.
PASSTHROUGH_SETTINGS = {"allow_extra_args": True, "ignore_unknown_options": True}


def is_pax_no_agent_invocation(args: list[str]) -> bool:
    """Return True when `args` targets a Pax command/flag that forbids `--agent`."""
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg in _PAX_NO_AGENT_FLAGS or arg in _PAX_SUBCOMMANDS:
            return True
        if arg in _PAX_VALUE_FLAGS:
            skip_next = True
    return False


def uses_pax_cli_only_flags(args: list[str]) -> bool:
    """Return True when `args` asks for a Pax CLI feature (headless, worktree, etc.)."""
    return any(arg.split("=", 1)[0] in _PAX_CLI_ONLY_FLAGS for arg in args)


def extract_model_arg(args: list[str]) -> tuple[str | None, list[str]]:
    """Pop `-m MODEL` / `--model MODEL` from `args`, returning `(model, remaining)`."""
    model: str | None = None
    remaining: list[str] = []
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-m", "--model") and i + 1 < len(args):
            model = args[i + 1]
            i += 2
        elif arg.startswith("--model="):
            model = arg.split("=", 1)[1]
            i += 1
        else:
            remaining.append(arg)
            i += 1
    return model, remaining


class PaxPassthroughGroup(TyperGroup):
    """Typer group that forwards unrecognized args straight to the root callback."""

    def invoke(self, ctx: typer.Context) -> Any:
        # SHIM(click): Inspect and clear private `ctx._protected_args` before
        # Click tries to resolve unknown flag values as subcommand names.
        if ctx._protected_args and ctx._protected_args[0] not in self.commands:
            ctx.args = [*ctx._protected_args, *ctx.args]
            ctx._protected_args = []
        return super().invoke(ctx)


def exec_pax(argv: list[str]) -> None:
    """Invoke Pax's native entry point (`.env` loading, splash, CLI) with `argv`."""
    sys.argv = ["pax", *argv]
    pax_main()
