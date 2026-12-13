"""Deterministic benchmark workloads and their isolated subprocess entry point."""

from __future__ import annotations

import asyncio
import gzip
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import aclosing
from pathlib import Path
from random import Random
from typing import Any

from pydantic import TypeAdapter
from pydantic_core import from_json, to_json

if __package__:
    from .report import FIXTURE_SEED, Asset, Case, Check, ImportModule, ImportProfile
else:
    from report import FIXTURE_SEED, Asset, Case, Check, ImportModule, ImportProfile

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "ara-web"
WORKER = Path(__file__).resolve()
FORBIDDEN_IMPORTS = frozenset({
    "pydantic_ai", "textual", "ag_ui", "starlette", "uvicorn", "httpx2", "opentelemetry",
    "claude_agent_sdk", "acp", "fastmcp", "fastmcp_tasks", "fastmcp_events",
})
CLI_PROGRAM = """
import runpy
import sys
sys.argv = sys.argv[1:]
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except SystemExit as exc:
    if exc.code:
        raise
if sys.flags.quiet:
    print("MODULES " + " ".join(sys.modules))
"""


def isolated_env(directory: Path) -> dict[str, str]:
    # Inherit executable discovery and locale, with isolated Ara, Python and npm config.
    env = {
        key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "SYSTEMROOT")
        if key in os.environ
    }
    env.update(
        HOME=str(directory), USERPROFILE=str(directory), XDG_CONFIG_HOME=str(directory / "config"),
        ARA_CONFIG_DIR=str(directory / "ara-config"), PYDANTIC_AI_NO_BANNER="1",
        NPM_CONFIG_UPDATE_NOTIFIER="false",
        PYTHONHASHSEED="0", NPM_CONFIG_OFFLINE="true", NO_COLOR="1",
    )
    return env


def subprocess_run(
    args: list[str], directory: Path, env: dict[str, str],
) -> tuple[float, subprocess.CompletedProcess[str]]:
    started = time.perf_counter()
    result = subprocess.run(
        args, cwd=directory, env=env, text=True, capture_output=True, timeout=120,
    )
    elapsed = (time.perf_counter() - started) * 1000
    if result.returncode:
        raise RuntimeError(f"{args[0]} exited {result.returncode}\n{result.stdout[-2000:]}\n{result.stderr[-2000:]}")
    return elapsed, result


def cli_cases(directory: Path, env: dict[str, str]) -> tuple[list[Case], list[ImportProfile], list[Check]]:
    script = str(Path(sys.executable).with_name("ara.exe" if os.name == "nt" else "ara"))
    cases, profiles, checks = [], [], []
    for label, args in (("ara", ["--help"]), ("ara perf", ["perf", "--help"])):
        command = [sys.executable, "-c", CLI_PROGRAM, script, *args]
        values = [subprocess_run([script, *args], directory, env)[0] for _ in range(5)]
        cases.append(Case.from_values(f"{label} cold help", "ms", values))

        _, hygiene = subprocess_run([sys.executable, "-q", *command[1:]], directory, env)
        modules = hygiene.stdout.rsplit("MODULES ", 1)[1].split()
        forbidden = [name for name in modules if name.split(".", 1)[0] in FORBIDDEN_IMPORTS]
        checks.append(Check(name=f"{label} import hygiene", passed=not forbidden, detail=", ".join(forbidden)))

        _, profile = subprocess_run([sys.executable, "-q", "-X", "importtime", *command[1:]], directory, env)
        profile_modules = profile.stdout.rsplit("MODULES ", 1)[1].split()
        parsed = re.findall(r"^import time:\s+(\d+)\s*\|\s*\d+\s*\|\s*(\S+)$", profile.stderr, re.M)
        ranked = sorted(parsed, key=lambda item: int(item[0]), reverse=True)[:10]
        profiles.append(ImportProfile(
            name=label, module_count=len(profile_modules),
            slowest=[ImportModule(name=name, self_us=int(us)) for us, name in ranked],
        ))
    return cases, profiles, checks


def agent_cases(
    directory: Path, env: dict[str, str], repeat: int,
) -> tuple[list[Case], list[Check]]:
    cases, checks = [], []
    for spec in ("py", "review", "ara"):
        elapsed, result = subprocess_run(
            [sys.executable, str(WORKER), "agent-cold", spec, "1"], directory, env,
        )
        cases.append(Case.from_values(f"{spec}.yaml cold", "ms", [elapsed]))
        _, warm = subprocess_run(
            [sys.executable, str(WORKER), "agent-warm", spec, str(repeat)], directory, env,
        )
        cold_data, warm_data = from_json(result.stdout), from_json(warm.stdout)
        cases.append(Case.from_values(f"{spec}.yaml warm", "ms", warm_data["values"]))
        checks.append(Check(
            name=f"{spec}.yaml capabilities", passed=cold_data["correct"] and warm_data["correct"],
        ))
    return cases, checks


def timed(operation: Callable[[], Any]) -> tuple[float, Any]:
    started = time.perf_counter()
    result = operation()
    return (time.perf_counter() - started) * 1000, result


def agent_worker(spec: str, repeat: int, *, warm: bool) -> dict[str, Any]:
    from pydantic_ai.models.test import TestModel

    from ara.agent_spec import AGENTS_DIR
    from ara.main import load_agent

    expected = {
        "py": {"CodeMode", "Shell", "FileSystem"},
        "review": {"CodeMode", "FileSystem"},
        "ara": {"CodeMode", "Shell", "FileSystem", "SubAgents", "DynamicWorkflow"},
    }[spec]
    path = AGENTS_DIR / f"{spec}.yaml"
    if warm:
        load_agent(path, model=TestModel())
    values = []
    correct = True
    for _ in range(repeat):
        model = TestModel()
        elapsed, agent = timed(lambda model=model: load_agent(path, model=model))
        values.append(elapsed)
        capabilities = {
            cap.get_serialization_name() or type(cap).__name__
            for cap in agent.root_capability.capabilities
        }
        correct &= expected <= capabilities and (spec != "review" or "Shell" not in capabilities)
    return {"values": values, "correct": correct}


def session_cases(directory: Path, repeat: int) -> tuple[list[Case], list[Check]]:
    from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart

    from ara.core.sessions import SessionStore, sanitize_resumed_messages

    store = SessionStore(directory / "sessions")
    cases = []
    by_operation: dict[str, dict[int, float]] = {name: {} for name in ("save", "load", "sanitize")}
    correct = True
    for size in (50, 500, 2000):
        random = Random(FIXTURE_SEED)
        messages = []
        for index in range((size - 2) // 4):
            tool_id = f"tool-{index}"
            word = f"fixture-{random.getrandbits(32):08x}"
            messages.extend((
                ModelRequest(parts=[UserPromptPart(word)]),
                ModelResponse(parts=[ToolCallPart("sample", {"value": word}, tool_call_id=tool_id)]),
                ModelRequest(parts=[ToolReturnPart("sample", word, tool_call_id=tool_id)]),
                ModelResponse(parts=[TextPart(word)]),
            ))
        while len(messages) < size - 1:
            messages.append(ModelRequest(parts=[UserPromptPart("last prompt")]))
        messages.append(ModelResponse(parts=[ToolCallPart("sample", {}, tool_call_id="dangling")]))

        operations = {
            "save": lambda messages=messages: store.save(
                session_id="benchmark", workspace_dir=directory, agent_name="benchmark",
                model="test", messages=messages,
            ),
            "load": lambda: store.load("benchmark", sanitize=False),
            "sanitize": lambda messages=messages: sanitize_resumed_messages(messages),
        }
        for operation, call in operations.items():
            values = []
            for _ in range(repeat):
                elapsed, result = timed(call)
                values.append(elapsed)
            if operation == "load":
                correct &= len(result[1]) == size and result[1][-1].parts[0].tool_call_id == "dangling"
            elif operation == "sanitize":
                correct &= result[-1].parts[-1].tool_call_id == "dangling" and isinstance(
                    result[-1].parts[-1], ToolReturnPart,
                )
            case = Case.from_values(f"session {operation} {size}", "ms", values)
            cases.append(case)
            by_operation[operation][size] = case.p50
    for operation, values in by_operation.items():
        ratio = (values[2000] / 2000) / (values[500] / 500) if values[500] else 0.0
        cases.append(Case.from_values(f"session {operation} per-message scaling", "ratio", [ratio], gated=False))
    return cases, [Check(name="session round trip and dangling tool closure", passed=correct)]


async def sse_worker(enabled: bool, repeat: int) -> dict[str, Any]:
    from ag_ui.encoder import EventEncoder
    from pydantic_ai import Agent
    from pydantic_ai.models.function import FunctionModel

    from ara.core.session import AraRuntime
    from ara.perf import read_process_memory
    from ara.settings import TelemetrySettings
    from ara.telemetry import configure_telemetry, shutdown_telemetry

    async def generate(_messages, _info):
        for _ in range(2048):
            yield "delta "

    configure_telemetry(settings=TelemetrySettings(
        enabled=False, perf_local=enabled, log_file=Path("worker.jsonl"),
    ))
    encoder = EventEncoder()
    times, rates, rss_deltas = [], [], []
    correct = True
    try:
        for _ in range(repeat):
            agent = Agent(FunctionModel(stream_function=generate), name="benchmark")
            async with aclosing(AraRuntime(
                agent, workspace_dir=Path.cwd(), enable_workspace=False, enable_permissions=False,
                enable_ask_user=False, enable_a2ui=False, mcp_servers=[],
            )) as runtime:
                before, _ = read_process_memory()
                started = time.perf_counter()
                count = chunks = 0
                last_type = None
                async for event in runtime.stream_run("benchmark prompt"):
                    frame = encoder.encode(event)
                    count += 1
                    chunks += event.type == "TEXT_MESSAGE_CONTENT"
                    last_type = event.type
                    correct &= frame.startswith("data:") or frame.startswith("event:")
                elapsed = (time.perf_counter() - started) * 1000
                after, _ = read_process_memory()
                times.append(elapsed)
                rates.append(count * 1000 / elapsed)
                if before is not None and after is not None:
                    rss_deltas.append(max(0, after - before))
                correct &= chunks == 2048 and last_type == "RUN_FINISHED"
                correct &= len(runtime.perf.recent()) == int(enabled)
    finally:
        shutdown_telemetry()
    return {"times": times, "rates": rates, "rss_deltas": rss_deltas, "correct": correct}


def sse_cases(directory: Path, env: dict[str, str], repeat: int) -> tuple[list[Case], list[Check]]:
    cases, checks, medians = [], [], []
    for enabled in (False, True):
        label = "perf_local on" if enabled else "perf_local off"
        _, result = subprocess_run(
            [sys.executable, str(WORKER), "sse", str(int(enabled)), str(repeat)], directory, env,
        )
        values = from_json(result.stdout)
        latency = Case.from_values(f"SSE wall ({label})", "ms", values["times"], gated=not enabled)
        medians.append(latency.p50)
        cases.extend((
            latency,
            Case.from_values(f"SSE throughput ({label})", "events/s", values["rates"], gated=not enabled),
        ))
        if values["rss_deltas"]:
            cases.append(Case.from_values(
                f"SSE RSS delta ({label})", "bytes", values["rss_deltas"], gated=False,
            ))
        checks.append(Check(name=f"SSE 2048 deltas and sample count ({label})", passed=values["correct"]))
    ratio = medians[1] / medians[0] if medians[0] else 0.0
    cases.append(Case.from_values("SSE perf_local wall ratio", "ratio", [ratio], gated=False))
    return cases, checks


def web_cases(directory: Path, env: dict[str, str]) -> tuple[list[Case], list[Asset], list[Check]]:
    output = directory / "web.json"
    subprocess_run(["pnpm", "run", "bench"], WEB, {**env, "ARA_BENCH_OUT": str(output)})
    cases = TypeAdapter(list[Case]).validate_json(output.read_bytes())
    bundle_dir = directory / "bundle"
    subprocess_run(["pnpm", "run", "build", "--outDir", str(bundle_dir)], WEB, env)
    assets = []
    for kind in ("js", "css"):
        for path in sorted((bundle_dir / "assets").glob(f"*.{kind}")):
            body = path.read_bytes()
            assets.append(Asset(
                path=path.relative_to(bundle_dir).as_posix(), kind=kind, raw_bytes=len(body),
                gzip_bytes=len(gzip.compress(body, compresslevel=9, mtime=0)),
            ))
    return cases, assets, [
        Check(name="web render workloads", passed=len(cases) == 4),
        Check(name="web production JS and CSS", passed={asset.kind for asset in assets} == {"js", "css"}),
    ]


if __name__ == "__main__":
    workload, mode, count = sys.argv[1:]
    if workload in ("agent-cold", "agent-warm"):
        result = agent_worker(mode, int(count), warm=workload == "agent-warm")
    elif workload == "sse":
        result = asyncio.run(sse_worker(mode == "1", int(count)))
    else:
        raise SystemExit(f"Unknown benchmark workload {workload}")
    print(to_json(result).decode())
