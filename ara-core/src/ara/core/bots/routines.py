"""Zero-dependency 5-field cron evaluator, per-bot routine persistence, and background scheduler."""

from __future__ import annotations

import asyncio
import builtins
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import RLock
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, Field

from ara.core.bots.models import BotProfile, RoutineSpec
from ara.core.bots.registry import BotRegistry
from ara.fs_utils import atomic_write_text

logger = logging.getLogger("ara.core.bots.routines")


def _parse_cron_field(expr: str, *, minimum: int, maximum: int, sunday_seven: bool = False) -> set[int]:
    values: set[int] = set()
    parse_max = 7 if sunday_seven else maximum
    for part in expr.split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"Empty cron field segment in {expr!r}")
        step = 1
        if "/" in token:
            base, raw_step = token.split("/", 1)
            step = int(raw_step)
            if step < 1:
                raise ValueError(f"Cron step must be >= 1: {token!r}")
        else:
            base = token
        if base == "*":
            start, end = minimum, maximum
        elif "-" in base:
            raw_start, raw_end = base.split("-", 1)
            start, end = int(raw_start), int(raw_end)
        else:
            start = end = int(base)
        if start < minimum or end > parse_max or start > end:
            raise ValueError(f"Cron value out of range [{minimum}, {parse_max}]: {token!r}")
        for value in range(start, end + 1, step):
            values.add(0 if (sunday_seven and value == 7) else value)
    if not values:
        raise ValueError(f"No values parsed from cron field {expr!r}")
    return values


class CronSchedule:
    """Minimal POSIX 5-field cron schedule (`minute hour dom month dow`, Sunday=0 or 7)."""

    def __init__(self, expression: str) -> None:
        parts = expression.strip().split()
        if len(parts) != 5:
            raise ValueError(
                f"Invalid cron expression {expression!r}; expected 5 fields (min hour dom month dow)."
            )
        self.expression = expression.strip()
        self.minutes = _parse_cron_field(parts[0], minimum=0, maximum=59)
        self.hours = _parse_cron_field(parts[1], minimum=0, maximum=23)
        self.dom = _parse_cron_field(parts[2], minimum=1, maximum=31)
        self.months = _parse_cron_field(parts[3], minimum=1, maximum=12)
        self.dow = _parse_cron_field(parts[4], minimum=0, maximum=6, sunday_seven=True)
        self._dom_any = parts[2].strip() == "*"
        self._dow_any = parts[4].strip() == "*"

    def matches(self, dt: datetime) -> bool:
        if dt.minute not in self.minutes or dt.hour not in self.hours or dt.month not in self.months:
            return False
        # Standard cron semantics: Python weekday Monday=0..Sunday=6 -> cron Sunday=0..Saturday=6.
        cron_dow = (dt.weekday() + 1) % 7
        dom_ok = dt.day in self.dom
        dow_ok = cron_dow in self.dow
        if not self._dom_any and not self._dow_any:
            return dom_ok or dow_ok
        return dom_ok and dow_ok

    def next_after(self, after_ts: float, *, timezone_name: str = "UTC") -> float:
        tz = _resolve_zone(timezone_name)
        # Step real UTC instants so nonexistent DST spring-forward local times are never matched
        # and ambiguous fall-back times (`fold == 1`) never fire twice.
        cur_utc = datetime.fromtimestamp(after_ts, tz=UTC).replace(second=0, microsecond=0) + timedelta(minutes=1)
        limit_utc = cur_utc + timedelta(days=366)
        while cur_utc <= limit_utc:
            local_dt = cur_utc.astimezone(tz)
            if local_dt.month not in self.months:
                if local_dt.day <= 26:
                    cur_utc += timedelta(hours=12)
                else:
                    cur_utc += timedelta(hours=1)
                continue
            if local_dt.fold == 0 and self.matches(local_dt):
                return cur_utc.timestamp()
            cur_utc += timedelta(minutes=1)
        raise ValueError(f"Cron expression {self.expression!r} has no match within 366 days.")


def _resolve_zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown timezone: {name!r}") from exc


def compute_next_run(spec: RoutineSpec, *, now: float | None = None) -> float | None:
    """Compute the next UTC timestamp when `spec` should run, or `None` when disabled."""
    if not spec.enabled:
        return None
    base = now if now is not None else time.time()
    if spec.cron:
        return CronSchedule(spec.cron).next_after(base, timezone_name=spec.timezone)
    if spec.interval_seconds is not None:
        anchor = spec.last_run_at if spec.last_run_at is not None else base
        candidate = anchor + spec.interval_seconds
        return candidate if candidate > base else base + spec.interval_seconds
    raise ValueError("Routine must specify either `cron` or `interval_seconds`.")


class _RoutinesFile(BaseModel):
    version: int = 1
    routines: list[RoutineSpec] = Field(default_factory=list)


class RoutineStore:
    """Per-bot atomic JSON persistence for scheduled routines."""

    def __init__(self, registry: BotRegistry) -> None:
        self._registry = registry
        self._lock = RLock()

    def _path_for(self, bot: BotProfile) -> Path:
        return self._registry.routines_path(bot)

    def _read_unlocked(self, bot: BotProfile) -> builtins.list[RoutineSpec]:
        path = self._path_for(bot)
        if not path.is_file():
            return []
        try:
            return list(_RoutinesFile.model_validate_json(path.read_text(encoding="utf-8")).routines)
        except Exception:
            return []

    def _write_unlocked(self, bot: BotProfile, routines: builtins.list[RoutineSpec]) -> None:
        payload = _RoutinesFile(routines=routines).model_dump_json(indent=2) + "\n"
        atomic_write_text(self._path_for(bot), payload, mode=0o600)

    def list(self, bot: BotProfile) -> builtins.list[RoutineSpec]:
        with self._lock:
            return self._read_unlocked(bot)

    def add(
        self,
        bot: BotProfile,
        *,
        name: str,
        prompt: str,
        cron: str | None = None,
        interval_seconds: int | None = None,
        timezone: str = "UTC",
        enabled: bool = True,
        target_thread_id: str = "home",
        post_to_slack_channel: str | None = None,
    ) -> RoutineSpec:
        if not cron and interval_seconds is None:
            raise ValueError("Routine requires either `cron` or `interval_seconds`.")
        if cron:
            CronSchedule(cron)
        _resolve_zone(timezone)
        spec = RoutineSpec(
            id=f"rt-{uuid4().hex[:8]}",
            bot_id=bot.id,
            name=name.strip() or "Routine",
            prompt=prompt.strip(),
            cron=cron.strip() if cron else None,
            interval_seconds=interval_seconds,
            timezone=timezone,
            enabled=enabled,
            target_thread_id=target_thread_id.strip() or bot.home_thread_id,
            post_to_slack_channel=post_to_slack_channel.strip() if post_to_slack_channel else None,
        )
        spec = spec.model_copy(update={"next_run_at": compute_next_run(spec)})
        with self._lock:
            routines = self._read_unlocked(bot)
            routines.append(spec)
            self._write_unlocked(bot, routines)
        return spec

    def update(self, bot: BotProfile, routine_id: str, **updates: object) -> RoutineSpec:
        with self._lock:
            routines = self._read_unlocked(bot)
            target = next((r for r in routines if r.id == routine_id), None)
            if target is None:
                raise FileNotFoundError(f"Routine not found: {routine_id}")
            patch = {k: v for k, v in updates.items() if v is not None}
            updated = target.model_copy(update=patch)
            if updated.cron:
                CronSchedule(updated.cron)
            _resolve_zone(updated.timezone)
            if any(k in patch for k in ("cron", "interval_seconds", "timezone", "enabled")):
                updated = updated.model_copy(update={"next_run_at": compute_next_run(updated)})
            self._write_unlocked(bot, [updated if r.id == routine_id else r for r in routines])
            return updated

    def remove(self, bot: BotProfile, routine_id: str) -> bool:
        with self._lock:
            routines = self._read_unlocked(bot)
            next_items = [r for r in routines if r.id != routine_id]
            if len(next_items) == len(routines):
                return False
            self._write_unlocked(bot, next_items)
            return True

    def record_execution(
        self,
        bot: BotProfile,
        routine_id: str,
        *,
        outcome: str,
        error: str | None = None,
        now: float | None = None,
    ) -> RoutineSpec | None:
        ts = now if now is not None else time.time()
        with self._lock:
            routines = self._read_unlocked(bot)
            target = next((r for r in routines if r.id == routine_id), None)
            if target is None:
                return None
            updated = target.model_copy(
                update={
                    "last_run_at": ts,
                    "last_outcome": outcome,
                    "last_error": error,
                }
            )
            updated = updated.model_copy(update={"next_run_at": compute_next_run(updated, now=ts)})
            self._write_unlocked(bot, [updated if r.id == routine_id else r for r in routines])
            return updated


RoutineExecutor = Callable[[BotProfile, RoutineSpec], Awaitable[str]]


class RoutineScheduler:
    """Async background loop checking due bot routines and dispatching them without overlapping."""

    def __init__(
        self,
        *,
        registry: BotRegistry,
        store: RoutineStore,
        executor: RoutineExecutor,
        poll_interval_seconds: float = 30.0,
    ) -> None:
        self._registry = registry
        self._store = store
        self._executor = executor
        self._poll_interval = max(1.0, poll_interval_seconds)
        self._task: asyncio.Task[None] | None = None
        self._in_flight: set[str] = set()
        self._running_tasks: set[asyncio.Task[None]] = set()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="ara-routine-scheduler")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        if self._running_tasks:
            for task in list(self._running_tasks):
                task.cancel()
            await asyncio.gather(*self._running_tasks, return_exceptions=True)
            self._running_tasks.clear()

    async def tick_once(self, *, now: float | None = None) -> list[str]:
        """Trigger any due routines once and return their routine IDs."""
        ts = now if now is not None else time.time()
        triggered: list[str] = []
        for bot in self._registry.list():
            for routine in self._store.list(bot):
                if not routine.enabled or routine.id in self._in_flight:
                    continue
                next_at = routine.next_run_at
                if next_at is None:
                    next_at = compute_next_run(routine, now=ts)
                    self._store.update(bot, routine.id, next_run_at=next_at)
                if next_at is not None and next_at <= ts:
                    self._spawn_routine(bot, routine)
                    triggered.append(routine.id)
        return triggered

    async def run_now(self, bot: BotProfile, routine_id: str) -> str:
        """Execute a routine immediately (never overlapping an in-flight run) and persist status."""
        routine = next((r for r in self._store.list(bot) if r.id == routine_id), None)
        if routine is None:
            raise FileNotFoundError(f"Routine not found: {routine_id}")
        if routine.id in self._in_flight:
            raise RuntimeError(f"Routine {routine.id} is already running.")
        self._in_flight.add(routine.id)
        try:
            return await self._execute_one(bot, routine)
        finally:
            self._in_flight.discard(routine.id)

    def _spawn_routine(self, bot: BotProfile, routine: RoutineSpec) -> None:
        self._in_flight.add(routine.id)
        task = asyncio.create_task(
            self._run_tracked(bot, routine),
            name=f"ara-routine-{bot.id}-{routine.id}",
        )
        self._running_tasks.add(task)
        task.add_done_callback(self._running_tasks.discard)

    async def _run_tracked(self, bot: BotProfile, routine: RoutineSpec) -> None:
        try:
            await self._execute_one(bot, routine)
        finally:
            self._in_flight.discard(routine.id)

    async def _execute_one(self, bot: BotProfile, routine: RoutineSpec) -> str:
        try:
            summary = await self._executor(bot, routine)
            self._store.record_execution(bot, routine.id, outcome="ok", error=None)
            return summary
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Routine %s for bot %s failed: %s", routine.id, bot.handle, exc)
            self._store.record_execution(bot, routine.id, outcome="error", error=str(exc))
            raise

    async def _loop(self) -> None:
        while True:
            try:
                await self.tick_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Routine scheduler tick failed")
            await asyncio.sleep(self._poll_interval)
