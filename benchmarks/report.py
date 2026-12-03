"""Offline benchmark report schema and regression gate."""

from collections import Counter
from datetime import datetime
from math import ceil
from statistics import median
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, NonNegativeInt, field_validator, model_validator
from rich.console import Console
from rich.table import Table

WORKLOAD_VERSION = 1
FIXTURE_SEED = 1523


class FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid", allow_inf_nan=False)


class Case(FrozenModel):
    name: str
    unit: Literal["ms", "events/s", "ratio", "bytes"]
    minimum: NonNegativeFloat
    p50: NonNegativeFloat
    p95: NonNegativeFloat
    maximum: NonNegativeFloat
    gated: bool = True

    @model_validator(mode="after")
    def validate_quantiles(self) -> "Case":
        if not self.minimum <= self.p50 <= self.p95 <= self.maximum:
            raise ValueError("Unordered timing quantiles")
        if self.gated and self.unit not in ("ms", "events/s"):
            raise ValueError("Only latency and throughput cases can be gated")
        return self

    @classmethod
    def from_values(
        cls, name: str, unit: Literal["ms", "events/s", "ratio", "bytes"],
        values: list[float], *, gated: bool = True,
    ) -> "Case":
        ordered = sorted(values)
        return cls(
            name=name, unit=unit, minimum=ordered[0], p50=median(ordered),
            p95=ordered[ceil(len(ordered) * 0.95) - 1], maximum=ordered[-1], gated=gated,
        )


class ImportModule(FrozenModel):
    name: str
    self_us: NonNegativeInt


class ImportProfile(FrozenModel):
    name: str
    module_count: NonNegativeInt
    slowest: list[ImportModule] = Field(max_length=10)


class Asset(FrozenModel):
    path: str
    kind: Literal["js", "css"]
    raw_bytes: NonNegativeInt
    gzip_bytes: NonNegativeInt


class Check(FrozenModel):
    name: str
    passed: bool
    detail: str = ""


class BenchReport(FrozenModel):
    schema_version: Literal[1]
    workload_version: int
    git_sha: str
    dirty: bool
    generated_at_utc: datetime
    python_version: str
    node_version: str | None
    platform: str
    architecture: str
    runner_class: str
    suite_wall_ms: NonNegativeFloat
    repeat: int = Field(ge=1)
    fixture_seed: int
    lockfile_hashes: dict[str, str]
    cases: list[Case] = Field(min_length=1)
    imports: list[ImportProfile]
    assets: list[Asset]
    checks: list[Check] = Field(min_length=1)

    @field_validator("schema_version", mode="before")
    @classmethod
    def validate_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("Expected an integer schema version")
        return value

    @model_validator(mode="after")
    def validate_names(self) -> "BenchReport":
        for label, names in (
            ("case", [case.name for case in self.cases]),
            ("asset", [asset.path for asset in self.assets]),
            ("check", [check.name for check in self.checks]),
            ("import profile", [profile.name for profile in self.imports]),
        ):
            if len(set(names)) != len(names):
                raise ValueError(f"Duplicate {label} names")
        return self


def bundle_totals(report: BenchReport, field: Literal["raw_bytes", "gzip_bytes"]) -> Counter[str]:
    totals: Counter[str] = Counter()
    for asset in report.assets:
        totals[asset.kind] += getattr(asset, field)
    return totals


def compare_reports(
    current: BenchReport, baseline: BenchReport, *,
    threshold_pct: float = 15.0, min_delta_ms: float = 5.0, max_bundle_growth_kb: float = 8.0,
) -> list[str]:
    if current.workload_version != baseline.workload_version or current.fixture_seed != baseline.fixture_seed:
        raise ValueError("Benchmark workload version or fixture seed differs")
    required = {case.name for case in current.cases if case.gated}
    baseline_required = {case.name for case in baseline.cases if case.gated}
    if missing := required ^ baseline_required:
        raise ValueError("Missing required cases: " + ", ".join(sorted(missing)))

    regressions = []
    previous = {case.name: case for case in baseline.cases}
    for case in current.cases:
        if not case.gated:
            continue
        before = previous[case.name]
        if case.unit != before.unit:
            raise ValueError(f"Benchmark unit differs for {case.name}")
        delta = case.p50 - before.p50 if case.unit == "ms" else before.p50 - case.p50
        floor = min_delta_ms if case.unit == "ms" else 0
        # A zero baseline has no meaningful relative change.
        if before.p50 > 0 and delta > floor and delta > before.p50 * threshold_pct / 100:
            regressions.append(f"{case.name}: {before.p50:.2f} → {case.p50:.2f} {case.unit}")

    before_bundle = bundle_totals(baseline, "gzip_bytes")
    after_bundle = bundle_totals(current, "gzip_bytes")
    if before_bundle.keys() != after_bundle.keys():
        raise ValueError("Missing required bundle types")
    for kind, size in sorted(after_bundle.items()):
        growth = size - before_bundle[kind]
        if growth > max_bundle_growth_kb * 1024:
            regressions.append(f"{kind} bundle gzip grew by {growth / 1024:.2f} KiB")
    return regressions


def exit_status(
    current: BenchReport, baseline: BenchReport | None, *, fail_on_regression: bool,
    threshold_pct: float = 15.0, min_delta_ms: float = 5.0, max_bundle_growth_kb: float = 8.0,
) -> tuple[int, list[str]]:
    failures = [f"{check.name}: {check.detail}" for check in current.checks if not check.passed]
    if failures:
        return 2, failures
    if baseline is None:
        return 0, []
    if any(not check.passed for check in baseline.checks):
        return 2, ["Baseline has failed correctness checks"]
    try:
        regressions = compare_reports(
            current, baseline, threshold_pct=threshold_pct, min_delta_ms=min_delta_ms,
            max_bundle_growth_kb=max_bundle_growth_kb,
        )
    except ValueError as exc:
        return 2, [str(exc)]
    return int(bool(regressions) and fail_on_regression), regressions


def print_report(report: BenchReport, console: Console) -> None:
    table = Table("Case", "Unit", "Min", "P50", "P95", "Max")
    for case in report.cases:
        table.add_row(
            case.name, case.unit, *(f"{metric:,.2f}" for metric in (
                case.minimum, case.p50, case.p95, case.maximum,
            )),
        )
    console.print(table)
    raw, compressed = bundle_totals(report, "raw_bytes"), bundle_totals(report, "gzip_bytes")
    for kind in sorted(raw):
        console.print(f"{kind.upper()} bundle  {raw[kind]:,} bytes raw  {compressed[kind]:,} bytes gzip")
    console.print(f"{sum(check.passed for check in report.checks)}/{len(report.checks)} checks passed")
    console.print(f"Suite wall time  {report.suite_wall_ms / 1000:.2f}s")
