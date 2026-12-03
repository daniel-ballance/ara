import { postClientPerf } from './agui';
import type { ClientPerfSample, RenderGroup } from './types';

const MAX_BATCH = 8;
const MAX_BYTES = 16_384;
const MAX_QUEUED = 32;
const PAINT_GRACE_MS = 250;
const MAX_COUNT = 1_000_000;
const MAX_MS = 86_400_000;
const MAX_US = MAX_MS * 1000;

type RenderKind = 'markdown' | 'highlight' | 'timeline';
type Timer = ReturnType<typeof setTimeout>;

export interface TraceContext {
  traceId: string;
  spanId: string;
  traceparent: string;
}

function hex(bytes: Uint8Array): string {
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('');
}

export function generateTraceContext(): TraceContext | null {
  if (!globalThis.crypto?.getRandomValues) return null;
  function nonzeroHex(size: number): string {
    const bytes = new Uint8Array(size);
    do {
      globalThis.crypto.getRandomValues(bytes);
    } while (bytes.every((byte) => byte === 0));
    return hex(bytes);
  }
  const traceId = nonzeroHex(16);
  const spanId = nonzeroHex(8);
  return { traceId, spanId, traceparent: `00-${traceId}-${spanId}-01` };
}

export function newRunId(): string {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = new Uint8Array(16);
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(bytes);
  else for (let index = 0; index < bytes.length; index++) bytes[index] = Math.random() * 256;
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const id = hex(bytes);
  return `${id.slice(0, 8)}-${id.slice(8, 12)}-${id.slice(12, 16)}-${id.slice(16, 20)}-${id.slice(20)}`;
}

interface Destination {
  baseUrl: string;
  token: string | null;
  samples: ClientPerfSample[];
  inFlight: boolean;
  timer?: Timer;
  flushPending: boolean;
}

interface Run {
  baseUrl: string;
  destination?: Destination;
  start: number;
  sample: ClientPerfSample;
  observer?: PerformanceObserver;
  paintScheduled: boolean;
  paintFrame?: number;
  paintTimer?: Timer;
  finishTimer?: Timer;
  finished: boolean;
  devtools: boolean;
}

const runs = new Map<string, Run>();
// Clearing the destination map creates a new auth generation. Late completions
// still reference their original destination, which can no longer send.
const destinations = new Map<string, Destination>();
let foreground: Run | undefined;
let visibleBaseUrl = '';
let visibleThreadId = '';
let queued = 0;
let devtools = false;
let listening = false;

export function configure(): void {
  try {
    devtools = globalThis.localStorage?.getItem('ara.perf.devtools') === '1';
  } catch {
    devtools = false;
  }
}

function visible(): boolean {
  return typeof document !== 'undefined' && document.visibilityState === 'visible';
}

function ingestFrames(run: Run, entries: PerformanceEntry[]): void {
  for (const { startTime, duration } of entries) {
    if (startTime < run.start) continue;
    const sample = run.sample;
    sample.jank_count = Math.min(MAX_COUNT, (sample.jank_count ?? 0) + 1);
    sample.jank_max_ms = Math.min(MAX_MS, Math.max(sample.jank_max_ms ?? 0, Math.round(duration)));
  }
}

function stopObserver(run: Run): void {
  if (!run.observer) return;
  ingestFrames(run, run.observer.takeRecords());
  run.observer.disconnect();
  run.observer = undefined;
}

function observeForeground(): void {
  const run = foreground;
  if (!run || run.finished || run.observer || !visible() || run.sample.jank_count === undefined) return;
  try {
    const observer = new PerformanceObserver((list) => ingestFrames(run, list.getEntries()));
    observer.observe({ type: 'long-animation-frame' });
    run.observer = observer;
  } catch {
    delete run.sample.jank_count;
    delete run.sample.jank_max_ms;
  }
}

function flushAll(): void {
  for (const destination of destinations.values()) void flush(destination);
}

function onVisibilityChange(): void {
  if (visible()) observeForeground();
  else onPageHide();
}

function onPageHide(): void {
  if (foreground) {
    stopObserver(foreground);
    clearPaint(foreground);
    if (foreground.finished) publish(foreground);
  }
  flushAll();
}

function listen(): void {
  if (listening || typeof document === 'undefined') return;
  listening = true;
  document.addEventListener('visibilitychange', onVisibilityChange);
  window.addEventListener('pagehide', onPageHide);
}

export function setForeground(baseUrl: string, threadId: string): void {
  visibleBaseUrl = baseUrl;
  visibleThreadId = threadId;
  if (!foreground && !runs.size) return;
  let next: Run | undefined;
  for (const run of runs.values()) {
    if (run.baseUrl === baseUrl && run.sample.thread_id === threadId) {
      next = run;
      break;
    }
  }
  if (foreground === next) return;
  if (foreground) {
    stopObserver(foreground);
    clearPaint(foreground);
    if (foreground.finished) publish(foreground);
  }
  foreground = next;
  observeForeground();
}

export function beginRun(
  runId: string,
  threadId: string,
  baseUrl: string,
  token: string | null,
  upload: boolean,
  trace: TraceContext | null,
): void {
  if ((!upload || !trace) && !devtools) return;
  for (const run of runs.values()) {
    if (run.baseUrl === baseUrl && run.sample.thread_id === threadId) {
      if (run.finished) publish(run);
      else cancelRun(run.sample.run_id);
    }
  }
  while (runs.size >= MAX_QUEUED) {
    const oldest = runs.keys().next().value;
    if (!oldest) break;
    cancelRun(oldest);
  }

  let destination: Destination | undefined;
  if (upload && trace) {
    destination = destinations.get(baseUrl);
    if (!destination) {
      destination = { baseUrl, token, samples: [], inFlight: false, flushPending: false };
      destinations.set(baseUrl, destination);
    }
  }
  const run: Run = {
    baseUrl,
    destination,
    start: performance.now(),
    sample: {
      thread_id: threadId,
      run_id: runId,
      trace_id: trace?.traceId ?? '',
      browser_span_id: trace?.spanId ?? '',
      request_epoch_ms: Date.now(),
      duration_ms: 0,
      event_count: 0,
    },
    finished: false,
    paintScheduled: false,
    devtools,
  };
  if (
    typeof PerformanceObserver !== 'undefined' &&
    PerformanceObserver.supportedEntryTypes?.includes('long-animation-frame')
  ) {
    run.sample.jank_count = 0;
    run.sample.jank_max_ms = 0;
  }
  if (run.devtools) performance.mark(`ara.turn.start.${runId}`);
  runs.set(runId, run);
  listen();
  if (baseUrl === visibleBaseUrl && threadId === visibleThreadId) {
    foreground = run;
    observeForeground();
  }
}

function elapsed(run: Run): number {
  return Math.min(MAX_MS, Math.max(0, Math.round(performance.now() - run.start)));
}

export function recordFirstEvent(runId: string): void {
  const run = runs.get(runId);
  if (!run || run.finished) return;
  run.sample.sse_first_event_ms ??= elapsed(run);
  run.sample.event_count = Math.min(MAX_COUNT, run.sample.event_count + 1);
}

export function renderStart(runId?: string): number {
  if (!foreground || (runId !== undefined && foreground.sample.run_id !== runId)) return -1;
  return performance.now();
}

export function recordRender(kind: RenderKind, start: number): void {
  const run = foreground;
  if (start < 0 || !run) return;
  const us = Math.min(MAX_US, Math.max(0, Math.round((performance.now() - start) * 1000)));
  const group: RenderGroup = (run.sample[kind] ??= { count: 0, total_us: 0, max_us: 0 });
  group.count = Math.min(MAX_COUNT, group.count + 1);
  group.total_us = Math.min(MAX_US, group.total_us + us);
  group.max_us = Math.max(group.max_us, us);
}

export function scheduleFirstPaint(runId: string, node: HTMLElement, isCurrent: () => boolean): void {
  const run = foreground;
  if (!run || run.sample.run_id !== runId || run.paintScheduled) return;
  run.paintScheduled = true;
  if (!visible() || !node.isConnected) return;
  run.paintFrame = requestAnimationFrame(() => {
    run.paintFrame = undefined;
    run.paintTimer = setTimeout(() => {
      run.paintTimer = undefined;
      if (run !== foreground || !isCurrent() || !visible() || !node.isConnected) return;
      const rect = node.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0 || rect.top >= window.innerHeight ||
          rect.left >= window.innerWidth || rect.bottom <= 0 || rect.right <= 0) return;
      run.sample.first_token_paint_ms = elapsed(run);
      if (run.finished) publish(run);
    }, 0);
  });
}

function clearPaint(run: Run): void {
  if (run.paintFrame !== undefined) cancelAnimationFrame(run.paintFrame);
  clearTimeout(run.paintTimer);
  run.paintFrame = undefined;
  run.paintTimer = undefined;
}

export function finishRun(runId: string): void {
  const run = runs.get(runId);
  if (!run || run.finished) return;
  run.finished = true;
  run.sample.duration_ms = elapsed(run);
  stopObserver(run);
  if (run === foreground && visible() && run.sample.first_token_paint_ms === undefined) {
    run.finishTimer = setTimeout(() => publish(run), PAINT_GRACE_MS);
  } else {
    publish(run);
  }
}

export function cancelRun(runId: string): void {
  const run = runs.get(runId);
  if (run) dispose(run);
}

function dispose(run: Run): void {
  clearPaint(run);
  clearTimeout(run.finishTimer);
  stopObserver(run);
  if (run.devtools) performance.clearMarks(`ara.turn.start.${run.sample.run_id}`);
  runs.delete(run.sample.run_id);
  if (foreground === run) foreground = undefined;
}

function publish(run: Run): void {
  const { destination, sample } = run;
  if (sample.first_token_paint_ms !== undefined &&
      sample.first_token_paint_ms > sample.duration_ms + PAINT_GRACE_MS) {
    delete sample.first_token_paint_ms;
  }
  if (run.devtools) {
    const name = `ara.turn.${sample.run_id}`;
    performance.measure(name, { start: run.start, duration: sample.duration_ms });
    performance.clearMeasures(name);
  }
  dispose(run);
  if (!destination || queued >= MAX_QUEUED) return;
  destination.samples.push(sample);
  queued++;
  if (destination.samples.length >= MAX_BATCH || !visible()) void flush(destination);
  else scheduleFlush(destination);
}

function scheduleFlush(destination: Destination): void {
  destination.timer ??= setTimeout(() => void flush(destination), 1000);
}

async function flush(destination: Destination): Promise<void> {
  if (destinations.get(destination.baseUrl) !== destination) return;
  clearTimeout(destination.timer);
  destination.timer = undefined;
  if (!destination.samples.length) return;
  if (destination.inFlight) {
    destination.flushPending = true;
    return;
  }
  const samples: ClientPerfSample[] = [];
  const batch = { schema_version: 1 as const, samples };
  const encoder = new TextEncoder();
  while (samples.length < MAX_BATCH && destination.samples.length) {
    const sample = destination.samples[0];
    samples.push(sample);
    if (encoder.encode(JSON.stringify(batch)).byteLength > MAX_BYTES) {
      samples.pop();
      if (samples.length) break;
    }
    destination.samples.shift();
    queued--;
  }
  if (!samples.length) return;
  destination.inFlight = true;
  destination.flushPending = false;
  try {
    await postClientPerf(destination.baseUrl, destination.token, batch);
  } catch {
    // Best-effort delivery. Never retry or interfere with interactive requests.
  } finally {
    destination.inFlight = false;
    if (destinations.get(destination.baseUrl) === destination && destination.samples.length) {
      if (destination.flushPending || destination.samples.length >= MAX_BATCH || !visible()) {
        void flush(destination);
      } else {
        scheduleFlush(destination);
      }
    }
  }
}

export function resetQueueForAuthChange(): void {
  for (const run of runs.values()) dispose(run);
  for (const destination of destinations.values()) {
    clearTimeout(destination.timer);
    destination.samples.length = 0;
  }
  destinations.clear();
  queued = 0;
  if (listening) {
    document.removeEventListener('visibilitychange', onVisibilityChange);
    window.removeEventListener('pagehide', onPageHide);
    listening = false;
  }
}
