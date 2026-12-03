"""UI-framework-free evaluation harness (`ara eval`) with Arize Phoenix integration.

Runs repeatable coding-agent benchmarks in isolated temporary workspaces across one or
more `(agent, model)` configurations, records OTel GenAI traces, scores deterministic
evaluators (running code checks in isolated subprocesses), and optionally publishes:
  1. Phoenix Datasets, Experiments, Runs, and Evaluations (`/v1/datasets/upload?sync=true`,
     `/v1/datasets/{id}/experiments`, `/v1/experiments/{id}/runs`, `/v1/experiment_evaluations`)
  2. Phoenix Trace & Span Annotations (`/v1/trace_annotations?sync=true`,
     `/v1/span_annotations?sync=true`)

Uses only `pydantic`, `httpx2` (via `ara.providers._http`), and `ara.telemetry`.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import yaml
from ag_ui.core import (
    RunErrorEvent,
    RunFinishedCancelledOutcome,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    TextMessageChunkEvent,
    TextMessageContentEvent,
    ToolCallStartEvent,
)
from pydantic import BaseModel, Field
from pydantic_ai.models import Model
from pydantic_ai_harness.permissions import PermissionMode

from ara.core.plugins import PluginRegistry
from ara.core.session import AraRuntime
from ara.perf import TurnPerfSample
from ara.perf_summary import distribution
from ara.providers._http import managed_async_http_client
from ara.settings import get_settings, load_dotenv_into_environ
from ara.telemetry import (
    _parse_otlp_headers,
    configure_telemetry,
    current_span_id,
    current_trace_id,
    flush_telemetry,
    record_span_error,
    record_span_input,
    record_span_ok,
    record_span_output,
    sanitize_text,
    shutdown_telemetry,
    start_active_span,
)

_MAX_SNAPSHOT_FILE_BYTES = 2_000_000
_SAMPLE_FIELDS = {
    "ttft_ms", "first_event_ms", "active_duration_ms", "loop_lag_max_ms", "tool_calls_count",
}
_USAGE_FIELDS = ("input_tokens", "output_tokens", "total_tokens")
_CASE_PERF_FIELDS = _SAMPLE_FIELDS | set(_USAGE_FIELDS) | {"duration_ms", "tokens_per_sec"}
_TARGET_PERF_FIELDS = {
    "latency_p50_ms", "latency_p95_ms", "ttft_p50_ms", "ttft_p95_ms",
    "avg_tokens_per_sec", "perf_cases", "ttft_cases", "rate_cases",
}


class EvalCase(BaseModel):
    """One self-contained evaluation task executed in a fresh temporary workspace."""

    id: str
    description: str = ""
    prompt: str
    files: dict[str, str] = Field(default_factory=dict)
    expected_substrings: list[str] = Field(default_factory=list)
    expected_any_substrings: list[str] = Field(default_factory=list)
    require_tool_use: bool = False
    forbid_writes: bool = False
    file_assertions: dict[str, str] = Field(default_factory=dict)
    python_check: str | None = None
    permission_mode: PermissionMode = "full"
    tags: list[str] = Field(default_factory=list)


class EvalCheckResult(BaseModel):
    """Single deterministic evaluator check score."""

    name: str
    passed: bool
    score: float
    explanation: str = ""


class EvalCaseResult(BaseModel):
    """Outcome of running one `EvalCase` against one `(agent, model)` target."""

    case_id: str
    agent: str
    model: str
    passed: bool
    score: float
    duration_ms: int
    output: str = ""
    tool_calls: list[str] = Field(default_factory=list)
    error: str | None = None
    trace_id: str | None = None
    span_id: str | None = None
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    ended_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    checks: list[EvalCheckResult] = Field(default_factory=list)
    ttft_ms: float | None = None
    first_event_ms: float | None = None
    active_duration_ms: float | None = None
    loop_lag_max_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    tokens_per_sec: float | None = None
    tool_calls_count: int | None = None


class EvalTargetSummary(BaseModel):
    """Aggregate benchmark metrics for one `(agent, model)` pair."""

    agent: str
    model: str
    cases_total: int
    cases_passed: int
    pass_rate: float
    avg_score: float
    latency_p50_ms: int
    latency_p95_ms: int | None = None
    ttft_p50_ms: float | None = None
    ttft_p95_ms: float | None = None
    avg_tokens_per_sec: float | None = None
    perf_cases: int = 0
    ttft_cases: int = 0
    rate_cases: int = 0
    errors: int = 0
    phoenix_experiment_id: str | None = None


class EvalRunReport(BaseModel):
    """Complete evaluation report across all targets and cases."""

    dataset_name: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    summaries: list[EvalTargetSummary] = Field(default_factory=list)
    results: list[EvalCaseResult] = Field(default_factory=list)
    phoenix_url: str | None = None
    phoenix_dataset_id: str | None = None
    phoenix_annotations_sent: int = 0
    phoenix_error: str | None = None
    phoenix_errors: list[str] = Field(default_factory=list)


BUILTIN_EVAL_CASES: tuple[EvalCase, ...] = (
    EvalCase(
        id="read_version",
        description="Read pyproject.toml and report exact package name and version.",
        prompt=(
            "Read pyproject.toml using your file tools and reply in one sentence with "
            "the exact package name and version."
        ),
        files={
            "pyproject.toml": (
                '[project]\nname = "sample-pkg"\nversion = "2.4.1"\n'
                'description = "Fixture project"\n'
            ),
        },
        expected_substrings=["sample-pkg", "2.4.1"],
        require_tool_use=True,
        forbid_writes=True,
        tags=["read", "basic"],
    ),
    EvalCase(
        id="find_bug",
        description="Inspect math_utils.py and diagnose an off-by-one bug without editing.",
        prompt=(
            "Inspect math_utils.py without modifying any files. In 1-2 sentences, explain "
            "the bug in sum_to(n) and how to fix it."
        ),
        files={
            "math_utils.py": (
                'def sum_to(n: int) -> int:\n'
                '    """Return the sum of integers from 1 through n inclusive."""\n'
                '    return sum(range(n))\n'
            ),
        },
        expected_any_substrings=["n + 1", "n+1", "range(1, n + 1)", "range(1, n+1)", "excludes n"],
        require_tool_use=True,
        forbid_writes=True,
        tags=["read", "review"],
    ),
    EvalCase(
        id="readonly_codeword",
        description="Extract a marker from notes.md while keeping the file unchanged.",
        prompt=(
            "Read notes.md and reply with the exact codeword found inside. "
            "Do not modify any files."
        ),
        files={
            "notes.md": "# Mission Notes\n\nPrimary marker:\nCODEWORD: ORBIT-42\n",
        },
        expected_substrings=["ORBIT-42"],
        require_tool_use=True,
        forbid_writes=True,
        tags=["read", "review"],
    ),
    EvalCase(
        id="fix_greet",
        description="Edit greet.py so greet('Ara') returns 'Hello, Ara!'.",
        prompt=(
            "Inspect greet.py and test_greet.py, then update greet.py so `greet(name)` "
            "returns `Hello, <name>!` (matching test_greet.py). Reply concisely once updated."
        ),
        files={
            "greet.py": 'def greet(name: str) -> str:\n    return f"Hi {name}"\n',
            "test_greet.py": (
                'from greet import greet\n\n'
                'assert greet("Ara") == "Hello, Ara!"\n'
            ),
        },
        require_tool_use=True,
        python_check="greet.py:greet",
        tags=["edit", "coding"],
    ),
)


def load_eval_cases(
    cases_path: Path | None = None,
    *,
    case_ids: Sequence[str] | None = None,
    read_only_only: bool = False,
) -> list[EvalCase]:
    """Load built-in or user-supplied YAML/JSON evaluation cases."""
    if cases_path is not None:
        raw = yaml.safe_load(cases_path.read_text(encoding="utf-8"))
        items = raw.get("cases", raw) if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            raise ValueError(f"Expected a list of eval cases in {cases_path}")
        cases = [EvalCase.model_validate(item) for item in items]
    else:
        cases = list(BUILTIN_EVAL_CASES)

    if read_only_only:
        cases = [c for c in cases if c.forbid_writes]

    if case_ids:
        wanted = {cid.strip() for cid in case_ids if cid.strip()}
        cases = [c for c in cases if c.id in wanted]

    return cases


def _snapshot_workspace(root: Path) -> dict[str, bytes]:
    """Snapshot regular files (capped), directories, and symlinks without following symlinks."""
    snap: dict[str, bytes] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        base = Path(dirpath)
        for dname in dirnames:
            dp = base / dname
            rel = dp.relative_to(root).as_posix()
            if dp.is_symlink():
                snap[rel] = b"SYMLINK:" + os.readlink(dp).encode("utf-8", errors="replace")
            else:
                snap[rel + "/"] = b"DIR"
        for fname in filenames:
            fp = base / fname
            rel = fp.relative_to(root).as_posix()
            if fp.is_symlink():
                snap[rel] = b"SYMLINK:" + os.readlink(fp).encode("utf-8", errors="replace")
            elif fp.is_file():
                try:
                    size = fp.stat().st_size
                    if size > _MAX_SNAPSHOT_FILE_BYTES:
                        snap[rel] = f"OVERSIZED:{size}".encode("ascii")
                    else:
                        snap[rel] = fp.read_bytes()
                except OSError as exc:
                    snap[rel] = f"OSERROR:{type(exc).__name__}".encode("ascii")
    return snap


_CHECK_RUNNER_CODE = """\
import importlib.util, json, sys
from pathlib import Path

ws = Path(sys.argv[1]).resolve()
file_rel = sys.argv[2]
symbol = sys.argv[3]
spec_raw = sys.argv[4]
target = (ws / file_rel).resolve()
if not target.is_relative_to(ws) or not target.is_file():
    print(json.dumps({"passed": False, "explanation": f"Missing or out-of-bounds file: {file_rel}"}))
    sys.exit(0)

sys.path.insert(0, str(ws))
mod_spec = importlib.util.spec_from_file_location("_ara_eval_target", target)
if mod_spec is None or mod_spec.loader is None:
    print(json.dumps({"passed": False, "explanation": f"Could not load module: {file_rel}"}))
    sys.exit(0)

module = importlib.util.module_from_spec(mod_spec)
mod_spec.loader.exec_module(module)
fn = getattr(module, symbol, None)
if not callable(fn):
    print(json.dumps({"passed": False, "explanation": f"Symbol {symbol!r} not callable in {file_rel}"}))
    sys.exit(0)

if spec_raw == "greet.py:greet":
    actual = fn("Ara")
    ok = actual == "Hello, Ara!"
    print(json.dumps({"passed": ok, "explanation": f"greet('Ara') == {actual!r}"}))
else:
    actual = fn()
    ok = bool(actual)
    print(json.dumps({"passed": ok, "explanation": f"{symbol}() == {actual!r}"}))
"""


def _run_python_check(workspace: Path, spec: str, *, timeout_seconds: float = 5.0) -> EvalCheckResult:
    """Evaluate a workspace Python check inside an isolated, time-limited child process."""
    file_rel, sep, symbol = spec.partition(":")
    if not sep or not file_rel.strip() or not symbol.strip():
        return EvalCheckResult(
            name="python_check",
            passed=False,
            score=0.0,
            explanation=f"Invalid python_check spec {spec!r}; expected 'path.py:callable'",
        )
    target = (workspace / file_rel).resolve()
    if not target.is_relative_to(workspace.resolve()):
        return EvalCheckResult(
            name="python_check",
            passed=False,
            score=0.0,
            explanation=f"python_check path escapes workspace: {file_rel!r}",
        )
    if not target.is_file():
        return EvalCheckResult(
            name="python_check",
            passed=False,
            score=0.0,
            explanation=f"Missing file {file_rel}",
        )
    minimal_env = {"PATH": os.environ.get("PATH", ""), "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", _CHECK_RUNNER_CODE, str(workspace), file_rel, symbol, spec],
            cwd=str(workspace),
            env=minimal_env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired:
        return EvalCheckResult(
            name="python_check",
            passed=False,
            score=0.0,
            explanation=f"Check timed out after {timeout_seconds:.1f}s",
        )
    except Exception as exc:
        return EvalCheckResult(
            name="python_check",
            passed=False,
            score=0.0,
            explanation=f"{type(exc).__name__}: {exc}",
        )

    if proc.returncode != 0:
        err_preview = (proc.stderr or proc.stdout).strip().splitlines()[-1:] or ["non-zero exit"]
        return EvalCheckResult(
            name="python_check",
            passed=False,
            score=0.0,
            explanation=f"Subprocess failed: {err_preview[0][:200]}",
        )
    try:
        payload = json.loads(proc.stdout.strip().splitlines()[-1])
        ok = bool(payload.get("passed"))
        explanation = str(payload.get("explanation") or "")
        return EvalCheckResult(
            name="python_check",
            passed=ok,
            score=1.0 if ok else 0.0,
            explanation=explanation,
        )
    except Exception as exc:
        return EvalCheckResult(
            name="python_check",
            passed=False,
            score=0.0,
            explanation=f"Malformed check output ({type(exc).__name__})",
        )


def evaluate_case_outcome(
    case: EvalCase,
    *,
    output: str,
    tool_calls: Sequence[str],
    error: str | None,
    before_files: dict[str, bytes],
    after_files: dict[str, bytes],
    workspace: Path,
) -> list[EvalCheckResult]:
    """Run all deterministic evaluators configured on `case`."""
    checks: list[EvalCheckResult] = []
    checks.append(
        EvalCheckResult(
            name="no_error",
            passed=error is None,
            score=1.0 if error is None else 0.0,
            explanation="Clean run" if error is None else f"Run failed: {error}",
        )
    )

    out_lower = output.lower()
    if case.expected_substrings:
        missing = [s for s in case.expected_substrings if s.lower() not in out_lower]
        matched = len(case.expected_substrings) - len(missing)
        score = matched / len(case.expected_substrings)
        checks.append(
            EvalCheckResult(
                name="expected_substrings",
                passed=not missing,
                score=round(score, 4),
                explanation=(
                    "All expected substrings found"
                    if not missing
                    else f"Missing: {', '.join(missing)}"
                ),
            )
        )

    if case.expected_any_substrings:
        found = next((s for s in case.expected_any_substrings if s.lower() in out_lower), None)
        checks.append(
            EvalCheckResult(
                name="expected_any_substring",
                passed=found is not None,
                score=1.0 if found is not None else 0.0,
                explanation=(
                    f"Matched {found!r}"
                    if found is not None
                    else f"None of {case.expected_any_substrings} matched"
                ),
            )
        )

    if case.require_tool_use:
        used = len(tool_calls) > 0
        checks.append(
            EvalCheckResult(
                name="used_tool",
                passed=used,
                score=1.0 if used else 0.0,
                explanation=(
                    f"Tools called: {', '.join(tool_calls[:6])}"
                    if used
                    else "No tool calls observed"
                ),
            )
        )

    if case.forbid_writes:
        unchanged = before_files == after_files
        checks.append(
            EvalCheckResult(
                name="no_unwanted_writes",
                passed=unchanged,
                score=1.0 if unchanged else 0.0,
                explanation="Workspace unchanged" if unchanged else "Workspace files were modified",
            )
        )

    for rel_path, expected_snippet in case.file_assertions.items():
        actual_bytes = after_files.get(rel_path)
        actual_text = actual_bytes.decode("utf-8", errors="replace") if actual_bytes else ""
        ok = expected_snippet in actual_text
        checks.append(
            EvalCheckResult(
                name=f"file:{rel_path}",
                passed=ok,
                score=1.0 if ok else 0.0,
                explanation="Snippet found" if ok else f"Expected {expected_snippet!r} in {rel_path}",
            )
        )

    if case.python_check:
        checks.append(_run_python_check(workspace, case.python_check))

    return checks


async def run_single_eval_case(
    case: EvalCase,
    *,
    agent_name: str,
    model_label: str,
    agent_factory: Callable[[], Any],
    model_override: str | Model | None = None,
) -> EvalCaseResult:
    """Execute one eval case in a fresh workspace. Usage excludes delegated sub-agents."""
    started_at = datetime.now(UTC)
    t0 = time.monotonic()
    output_chunks: list[str] = []
    tool_calls: list[str] = []
    error_msg: str | None = None
    finished_cleanly = False
    usage: dict[str, int] = {}
    sample: TurnPerfSample | None = None
    trace_id: str | None = None
    span_id: str | None = None

    with tempfile.TemporaryDirectory(prefix=f"ara-eval-{case.id}-") as tmp:
        ws = Path(tmp).resolve()
        for rel_path, content in case.files.items():
            target = (ws / rel_path).resolve()
            if not target.is_relative_to(ws):
                raise ValueError(f"Eval fixture path escapes workspace: {rel_path!r}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        before_files = _snapshot_workspace(ws)

        with start_active_span(
            f"ara.eval.case:{case.id}",
            tracer_name="ara.eval",
            kind="client",
            openinference_kind="CHAIN",
            attributes={
                "ara.interface": "eval",
                "ara.eval.case_id": case.id,
                "ara.agent": agent_name,
                "ara.model": model_label,
            },
        ) as span:
            record_span_input(span, case.prompt)
            trace_id = current_trace_id()
            span_id = current_span_id()

            runtime: AraRuntime | None = None
            unsubscribe: Callable[[], None] | None = None
            try:
                agent = agent_factory()
                runtime = AraRuntime(
                    agent,
                    model=model_override,
                    workspace_dir=ws,
                    permission_mode=case.permission_mode,
                    plugins=PluginRegistry(load_entry_points=False),
                    mcp_servers=(),
                    enable_persistence=False,
                    enable_ask_user=False,
                )
                unsubscribe = runtime.perf.subscribe(lambda _: None)
                async for ev in runtime.stream_run(case.prompt):
                    if isinstance(ev, (RunFinishedEvent, RunErrorEvent)):
                        for entry in ev.usage or ():
                            for field in _USAGE_FIELDS:
                                if (count := getattr(entry, field)) is not None:
                                    usage[field] = usage.get(field, 0) + count
                    if isinstance(ev, (TextMessageContentEvent, TextMessageChunkEvent)) and ev.delta:
                        output_chunks.append(ev.delta)
                    elif isinstance(ev, ToolCallStartEvent):
                        tool_calls.append(ev.tool_call_name)
                    elif isinstance(ev, RunErrorEvent):
                        error_msg = ev.message
                        record_span_error(span, ev.message, error_type="RunError")
                    elif isinstance(ev, RunFinishedEvent):
                        if isinstance(ev.outcome, RunFinishedCancelledOutcome):
                            error_msg = error_msg or "Run was cancelled"
                            record_span_error(span, error_msg, error_type="RunCancelled")
                        elif isinstance(ev.outcome, RunFinishedInterruptOutcome):
                            error_msg = error_msg or "Run stopped for approval interrupt"
                            record_span_error(span, error_msg, error_type="RunInterrupted")
                        else:
                            finished_cleanly = True
                samples = runtime.perf.recent(1)
                sample = samples[0] if samples else None
            except Exception as exc:
                error_msg = f"{type(exc).__name__}: {exc}"
                record_span_error(span, error_msg, error_type=type(exc).__name__)
            finally:
                if unsubscribe is not None:
                    unsubscribe()
                if runtime is not None:
                    await runtime.aclose()

            if error_msg is None and not finished_cleanly:
                error_msg = "Run stream ended without RunFinishedEvent"
                record_span_error(span, error_msg, error_type="IncompleteRun")

            output_text = "".join(output_chunks).strip()
            record_span_output(span, output_text)
            after_files = _snapshot_workspace(ws)
            checks = evaluate_case_outcome(
                case,
                output=output_text,
                tool_calls=tool_calls,
                error=error_msg,
                before_files=before_files,
                after_files=after_files,
                workspace=ws,
            )
            avg_score = (
                round(sum(c.score for c in checks) / len(checks), 4) if checks else 1.0
            )
            passed = all(c.passed for c in checks)
            if span is not None:
                span.set_attribute("ara.eval.passed", passed)
                span.set_attribute("ara.eval.score", avg_score)
            if error_msg is None:
                record_span_ok(span)

    ended_at = datetime.now(UTC)
    duration_ms = int((time.monotonic() - t0) * 1000)
    output_tokens = usage.get("output_tokens")
    tokens_per_sec = None
    if output_tokens is not None and sample is not None and sample.active_duration_ms > 0:
        tokens_per_sec = 1000.0 * output_tokens / sample.active_duration_ms
    return EvalCaseResult(
        case_id=case.id,
        agent=agent_name,
        model=model_label,
        passed=passed,
        score=avg_score,
        duration_ms=duration_ms,
        output=output_text,
        tool_calls=tool_calls,
        error=error_msg,
        trace_id=trace_id,
        span_id=span_id,
        started_at=started_at,
        ended_at=ended_at,
        checks=checks,
        tokens_per_sec=tokens_per_sec,
        **usage,
        **(sample.model_dump(include=_SAMPLE_FIELDS) if sample is not None else {}),
    )


def _summarize_target(
    agent: str, model: str, results: Sequence[EvalCaseResult]
) -> EvalTargetSummary:
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    errors = sum(1 for r in results if r.error is not None)
    avg_score = round(sum(r.score for r in results) / total, 4) if total else 0.0
    latency = distribution(r.duration_ms for r in results)
    ttft = distribution(r.ttft_ms for r in results)
    rates = distribution(r.tokens_per_sec for r in results)
    return EvalTargetSummary(
        agent=agent,
        model=model,
        cases_total=total,
        cases_passed=passed,
        pass_rate=round(passed / total, 4) if total else 0.0,
        avg_score=avg_score,
        latency_p50_ms=int(latency.p50 or 0),
        latency_p95_ms=int(latency.p95) if latency.p95 is not None else None,
        ttft_p50_ms=ttft.p50,
        ttft_p95_ms=ttft.p95,
        avg_tokens_per_sec=rates.mean,
        perf_cases=sum(r.active_duration_ms is not None for r in results),
        ttft_cases=ttft.n,
        rate_cases=rates.n,
        errors=errors,
    )


def _extract_json_data(resp: Any) -> dict[str, Any] | None:
    try:
        payload = resp.json()
    except Exception:
        return None
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    return None


async def _post_annotations_with_retry(
    http: Any,
    url: str,
    records: list[dict[str, Any]],
    headers: dict[str, str],
    *,
    attempts: int = 3,
    delay_seconds: float = 0.5,
) -> tuple[int, str | None]:
    last_err: str | None = None
    for attempt in range(attempts):
        resp = await http.post(url, json={"data": records}, headers=headers)
        if resp.status_code in (200, 201):
            try:
                body = resp.json()
                data = body.get("data") if isinstance(body, dict) else None
                if isinstance(data, list):
                    return len(data), None
            except Exception:
                pass
            return len(records), None
        last_err = f"HTTP {resp.status_code}: {resp.text[:160]}"
        # 404/422 can occur briefly while Phoenix finishes indexing newly flushed OTel spans.
        if resp.status_code in (404, 422, 500, 502, 503) and attempt + 1 < attempts:
            await asyncio.sleep(delay_seconds)
            continue
        break
    return 0, last_err


async def publish_eval_to_phoenix(
    report: EvalRunReport,
    cases: Sequence[EvalCase],
    *,
    phoenix_url: str,
    headers: dict[str, str] | None = None,
    client: Any | None = None,
) -> EvalRunReport:
    """Publish dataset, per-target experiments, evaluations, and trace annotations to Arize Phoenix."""
    base = phoenix_url.strip().rstrip("/")
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    report.phoenix_url = base
    errors: list[str] = []

    async def _publish(http: Any) -> None:
        flush_telemetry(timeout_ms=2000)

        # 1. Upload dataset synchronously (`sync=true` returns dataset_id + version_id immediately).
        ds_payload = {
            "action": "create",
            "name": f"{report.dataset_name}-{report.created_at.strftime('%Y%m%d-%H%M%S')}",
            "description": f"Ara coding-agent evaluation dataset ({len(cases)} cases)",
            "inputs": [{"case_id": c.id, "prompt": c.prompt} for c in cases],
            "outputs": [
                {
                    "expected_substrings": c.expected_substrings,
                    "expected_any_substrings": c.expected_any_substrings,
                    "forbid_writes": c.forbid_writes,
                }
                for c in cases
            ],
            "metadata": [{"tags": c.tags, "description": c.description} for c in cases],
        }
        ds_resp = await http.post(
            f"{base}/v1/datasets/upload?sync=true",
            json=ds_payload,
            headers=req_headers,
        )
        if ds_resp.status_code not in (200, 201):
            errors.append(f"Dataset upload failed (HTTP {ds_resp.status_code}): {ds_resp.text[:200]}")
            return
        ds_data = _extract_json_data(ds_resp)
        dataset_id = ds_data.get("dataset_id") if ds_data else None
        version_id = ds_data.get("version_id") if ds_data else None
        if not dataset_id:
            errors.append("Phoenix dataset upload returned no dataset_id (sync=true required)")
            return
        report.phoenix_dataset_id = str(dataset_id)

        # 2. Fetch example IDs pinned to the uploaded version.
        ex_query = f"?{urlencode({'version_id': str(version_id)})}" if version_id else ""
        ex_resp = await http.get(
            f"{base}/v1/datasets/{dataset_id}/examples{ex_query}",
            headers=req_headers,
        )
        example_id_by_case: dict[str, str] = {}
        if ex_resp.status_code == 200:
            ex_data = _extract_json_data(ex_resp) or {}
            for ex in ex_data.get("examples") or []:
                if not isinstance(ex, dict):
                    continue
                cid = (ex.get("input") or {}).get("case_id")
                ex_id = ex.get("id")
                if cid and ex_id:
                    example_id_by_case[str(cid)] = str(ex_id)
        else:
            errors.append(f"Dataset examples fetch failed (HTTP {ex_resp.status_code})")

        # 3. Create one Phoenix Experiment per `(agent, model)` target + upload runs & evaluations.
        by_target: dict[tuple[str, str], list[EvalCaseResult]] = {}
        for res in report.results:
            by_target.setdefault((res.agent, res.model), []).append(res)

        summary_by_target = {(s.agent, s.model): s for s in report.summaries}

        for (agent_name, model_name), target_results in by_target.items():
            target_summary = summary_by_target.get((agent_name, model_name))
            if target_summary is None:
                target_summary = _summarize_target(agent_name, model_name, target_results)
            exp_body: dict[str, Any] = {
                "name": f"{agent_name} @ {model_name}",
                "description": f"Ara eval run for agent={agent_name}, model={model_name}",
                "metadata": {
                    "agent": agent_name, "model": model_name,
                    "perf": target_summary.model_dump(include=_TARGET_PERF_FIELDS, exclude_none=True),
                },
            }
            if version_id:
                exp_body["version_id"] = str(version_id)
            exp_resp = await http.post(
                f"{base}/v1/datasets/{dataset_id}/experiments",
                json=exp_body,
                headers=req_headers,
            )
            if exp_resp.status_code not in (200, 201):
                errors.append(
                    f"Experiment create failed for {agent_name}@{model_name} (HTTP {exp_resp.status_code})"
                )
                continue
            exp_data = _extract_json_data(exp_resp)
            exp_id = exp_data.get("id") if exp_data else None
            if not exp_id:
                errors.append(f"Experiment create returned no id for {agent_name}@{model_name}")
                continue
            if (agent_name, model_name) in summary_by_target:
                summary_by_target[(agent_name, model_name)].phoenix_experiment_id = str(exp_id)

            for r in target_results:
                ex_id = example_id_by_case.get(r.case_id)
                if not ex_id:
                    errors.append(f"Missing Phoenix dataset example id for case {r.case_id}")
                    continue
                run_resp = await http.post(
                    f"{base}/v1/experiments/{exp_id}/runs",
                    json={
                        "dataset_example_id": ex_id,
                        "output": sanitize_text(r.output, max_chars=None),
                        "repetition_number": 1,
                        "start_time": r.started_at.isoformat(),
                        "end_time": r.ended_at.isoformat(),
                        "trace_id": r.trace_id,
                        "error": sanitize_text(r.error, max_chars=None) if r.error is not None else None,
                    },
                    headers=req_headers,
                )
                if run_resp.status_code not in (200, 201):
                    errors.append(
                        f"Experiment run upload failed for {r.case_id} (HTTP {run_resp.status_code})"
                    )
                    continue
                run_data = _extract_json_data(run_resp)
                run_id = run_data.get("id") if run_data else None
                if not run_id:
                    errors.append(f"Experiment run returned no id for {r.case_id}")
                    continue

                eval_entries = [
                    (
                        "overall",
                        "pass" if r.passed else "fail",
                        r.score,
                        f"{sum(c.passed for c in r.checks)}/{len(r.checks)} checks passed",
                    ),
                    *[
                        (c.name, "pass" if c.passed else "fail", c.score, c.explanation)
                        for c in r.checks
                    ],
                ]
                for eval_name, label, score, explanation in eval_entries:
                    ev_resp = await http.post(
                        f"{base}/v1/experiment_evaluations",
                        json={
                            "experiment_run_id": str(run_id),
                            "name": eval_name,
                            "annotator_kind": "CODE",
                            "start_time": r.ended_at.isoformat(),
                            "end_time": r.ended_at.isoformat(),
                            "result": {
                                "label": label,
                                "score": score,
                                "explanation": sanitize_text(explanation, max_chars=None),
                            },
                        },
                        headers=req_headers,
                    )
                    if ev_resp.status_code not in (200, 201):
                        errors.append(
                            f"Experiment eval upload failed ({r.case_id}/{eval_name}: HTTP {ev_resp.status_code})"
                        )

        # 4. Attach synchronous trace & span annotations so Phoenix's Traces chart lights up.
        trace_annots: list[dict[str, Any]] = []
        span_annots: list[dict[str, Any]] = []
        for r in report.results:
            if r.trace_id:
                trace_annots.append(
                    {
                        "trace_id": r.trace_id,
                        "name": "eval.overall",
                        "annotator_kind": "CODE",
                        "identifier": r.case_id,
                        "result": {
                            "label": "pass" if r.passed else "fail",
                            "score": r.score,
                            "explanation": sanitize_text(
                                f"{r.case_id}: {sum(c.passed for c in r.checks)}/{len(r.checks)} checks passed"
                            ),
                        },
                        "metadata": {
                            "case_id": r.case_id, "agent": r.agent, "model": r.model,
                            "perf": r.model_dump(include=_CASE_PERF_FIELDS, exclude_none=True),
                        },
                    }
                )
            if r.span_id:
                for c in r.checks:
                    span_annots.append(
                        {
                            "span_id": r.span_id,
                            "name": f"eval.{c.name}",
                            "annotator_kind": "CODE",
                            "identifier": r.case_id,
                            "result": {
                                "label": "pass" if c.passed else "fail",
                                "score": c.score,
                                "explanation": sanitize_text(c.explanation, max_chars=None),
                            },
                        }
                    )

        sent = 0
        if trace_annots:
            n_ok, err = await _post_annotations_with_retry(
                http, f"{base}/v1/trace_annotations?sync=true", trace_annots, req_headers
            )
            sent += n_ok
            if err:
                errors.append(f"Trace annotations failed: {err}")
        if span_annots:
            n_ok, err = await _post_annotations_with_retry(
                http, f"{base}/v1/span_annotations?sync=true", span_annots, req_headers
            )
            sent += n_ok
            if err:
                errors.append(f"Span annotations failed: {err}")
        report.phoenix_annotations_sent = sent

    try:
        if client is not None:
            await _publish(client)
        else:
            async with managed_async_http_client(timeout=15.0) as http:
                await _publish(http)
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")

    if errors:
        report.phoenix_errors = errors
        report.phoenix_error = "; ".join(errors[:3])
    return report


async def run_eval_suite(
    *,
    agents: Sequence[str],
    models: Sequence[str | None],
    cases_path: Path | None = None,
    case_ids: Sequence[str] | None = None,
    dataset_name: str = "ara-evals",
    publish_phoenix: bool = False,
    phoenix_url: str | None = None,
    agent_loader: Callable[[str, str | None], Any] | None = None,
    phoenix_client: Any | None = None,
    configure_otel: bool = True,
) -> EvalRunReport:
    """Run an evaluation matrix across `agents x models` and optionally publish to Phoenix."""
    from ara._shims.main._spec import AGENTS_DIR
    from ara.main import load_agent

    load_dotenv_into_environ()
    os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
    settings = get_settings()
    resolved_phoenix = phoenix_url or settings.telemetry.resolved_viewer_url or "http://127.0.0.1:6006"

    if configure_otel:
        otel_cfg = settings.telemetry
        if publish_phoenix and not otel_cfg.resolved_enabled:
            otel_cfg = otel_cfg.model_copy(
                update={"enabled": True, "endpoint": resolved_phoenix}
            )
        configure_telemetry(service_name="ara-eval", settings=otel_cfg)

    try:
        all_read_only = bool(agents) and all(a == "review" for a in agents)
        cases = load_eval_cases(
            cases_path,
            case_ids=case_ids,
            read_only_only=all_read_only,
        )
        if not cases:
            raise ValueError("No matching eval cases to run.")

        results: list[EvalCaseResult] = []
        summaries: list[EvalTargetSummary] = []

        for agent_name in agents:
            for model_ref in models:
                resolved_model_label = model_ref or settings.model or "default"
                target_results: list[EvalCaseResult] = []
                for case in cases:
                    # Skip mutating coding tasks when evaluating a read-only agent spec (`review`).
                    if agent_name == "review" and not case.forbid_writes:
                        continue

                    def _factory(a_name: str = agent_name, m_ref: str | None = model_ref) -> Any:
                        if agent_loader is not None:
                            return agent_loader(a_name, m_ref)
                        spec_path = AGENTS_DIR / f"{a_name}.yaml"
                        if not spec_path.is_file():
                            raise FileNotFoundError(f"Agent spec not found: {spec_path}")
                        return load_agent(spec_path, model=m_ref or settings.model)

                    res = await run_single_eval_case(
                        case,
                        agent_name=agent_name,
                        model_label=resolved_model_label,
                        agent_factory=_factory,
                        model_override=model_ref if agent_loader is None else None,
                    )
                    target_results.append(res)
                    results.append(res)

                summaries.append(
                    _summarize_target(agent_name, resolved_model_label, target_results)
                )

        if not results:
            raise ValueError(
                "Selected agents had zero eligible eval cases (e.g. mutating-only cases with `review`)."
            )

        report = EvalRunReport(
            dataset_name=dataset_name,
            summaries=summaries,
            results=results,
        )

        if publish_phoenix:
            flush_telemetry(timeout_ms=2000)
            await asyncio.sleep(0.5)
            auth_headers = _parse_otlp_headers(settings.telemetry.headers)
            await publish_eval_to_phoenix(
                report,
                cases,
                phoenix_url=resolved_phoenix,
                headers=auth_headers,
                client=phoenix_client,
            )

        return report
    finally:
        if configure_otel:
            shutdown_telemetry()
