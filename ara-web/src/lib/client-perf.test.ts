import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  beginRun, cancelRun, configure, finishRun, generateTraceContext, newRunId,
  recordFirstEvent, recordRender, renderStart, resetQueueForAuthChange,
  scheduleFirstPaint, setForeground,
} from './client-perf';
import type { ClientPerfBatch } from './types';

const trace = { traceId: '1'.repeat(32), spanId: '2'.repeat(16), traceparent: '' };
const base = '/p/work';
const fetchMock = vi.fn<typeof fetch>();
let documentMock: EventTarget & { visibilityState: string };
let windowMock: EventTarget & { innerHeight: number; innerWidth: number };
let nextFrame: number;
const frames = new Map<number, FrameRequestCallback>();

function paintFrame() {
  const callbacks = [...frames.values()];
  frames.clear();
  for (const callback of callbacks) callback(performance.now());
}

function element(top = 10) {
  return {
    isConnected: true,
    getBoundingClientRect: () => ({ top, bottom: top + 20, left: 10, right: 40, width: 30, height: 20 }),
  } as HTMLElement;
}

function start(id = 'run', thread = 'thread', destination = base, token = 'secret') {
  setForeground(destination, thread);
  beginRun(id, thread, destination, token, true, trace);
}

function posted(index = 0): ClientPerfBatch {
  return JSON.parse(String(fetchMock.mock.calls[index][1]?.body));
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance', 'Date'] });
  fetchMock.mockReset().mockResolvedValue(new Response(null, { status: 204 }));
  documentMock = Object.assign(new EventTarget(), { visibilityState: 'visible' });
  windowMock = Object.assign(new EventTarget(), { innerHeight: 800, innerWidth: 1200 });
  vi.stubGlobal('document', documentMock);
  vi.stubGlobal('window', windowMock);
  vi.stubGlobal('fetch', fetchMock);
  vi.stubGlobal('PerformanceObserver', undefined);
  vi.stubGlobal('localStorage', { getItem: () => null });
  vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => {
    frames.set(++nextFrame, callback);
    return nextFrame;
  });
  vi.stubGlobal('cancelAnimationFrame', (id: number) => frames.delete(id));
  nextFrame = 0;
  configure();
});

afterEach(() => {
  resetQueueForAuthChange();
  frames.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe('trace context', () => {
  it('redraws zero identifiers and uses canonical W3C formatting', () => {
    let calls = 0;
    vi.stubGlobal('crypto', {
      getRandomValues: (bytes: Uint8Array) => bytes.fill([0, 1, 0, 2][calls++] ?? 3),
    });
    const ctx = generateTraceContext();
    expect(ctx?.traceparent).toBe(`00-${'01'.repeat(16)}-${'02'.repeat(8)}-01`);
    expect(calls).toBe(4);
    expect(newRunId()).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    vi.stubGlobal('crypto', undefined);
    expect(generateTraceContext()).toBeNull();
    expect(newRunId()).toHaveLength(36);
  });
});

describe('client performance', () => {
  it('takes the no-clock, no-observer path when disabled', () => {
    const clock = vi.spyOn(performance, 'now');
    const epoch = vi.spyOn(Date, 'now');
    const observer = vi.fn();
    Object.assign(observer, { supportedEntryTypes: ['long-animation-frame'] });
    vi.stubGlobal('PerformanceObserver', observer);
    beginRun('run', 'thread', base, null, false, null);
    recordFirstEvent('run');
    recordRender('timeline', renderStart());
    finishRun('run');
    expect(clock).not.toHaveBeenCalled();
    expect(epoch).not.toHaveBeenCalled();
    expect(observer).not.toHaveBeenCalled();
  });

  it('measures first decoded event, a render group, drained frames, and one-token paint after finish', async () => {
    const disconnect = vi.fn();
    const observe = vi.fn();
    vi.stubGlobal('PerformanceObserver', class {
      static supportedEntryTypes = ['long-animation-frame'];
      observe = observe;
      disconnect = disconnect;
      takeRecords = () => [{ startTime: 1, duration: 71, scripts: [{ sourceURL: 'private' }] }];
    });
    start();
    await vi.advanceTimersByTimeAsync(5);
    recordFirstEvent('run');
    const started = renderStart('run');
    await vi.advanceTimersByTimeAsync(4);
    recordRender('markdown', started);
    recordFirstEvent('run');
    finishRun('run');
    scheduleFirstPaint('run', element(), () => true);
    await vi.advanceTimersByTimeAsync(11);
    paintFrame();
    expect(fetchMock).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1000);

    expect(observe).toHaveBeenCalledWith({ type: 'long-animation-frame' });
    expect(disconnect).toHaveBeenCalledOnce();
    expect(posted().samples[0]).toMatchObject({
      duration_ms: 9, event_count: 2, sse_first_event_ms: 5, first_token_paint_ms: 20,
      jank_count: 1, jank_max_ms: 71, markdown: { count: 1, total_us: 4000, max_us: 4000 },
    });
    expect(JSON.stringify(posted())).not.toContain('private');
    expect(fetchMock).toHaveBeenCalledWith(`${base}/telemetry/client`, expect.objectContaining({
      method: 'POST', keepalive: true, redirect: 'error', credentials: 'omit',
      headers: { 'Content-Type': 'application/json', Authorization: 'Bearer secret' },
    }));
  });

  it.each(['hidden', 'offscreen', 'superseded'])('omits %s paint and unsupported frame timing', async (variant) => {
    start();
    scheduleFirstPaint('run', element(variant === 'offscreen' ? 800 : 10), () => variant !== 'superseded');
    finishRun('run');
    if (variant === 'hidden') {
      documentMock.visibilityState = 'hidden';
      documentMock.dispatchEvent(new Event('visibilitychange'));
    }
    paintFrame();
    await vi.advanceTimersByTimeAsync(1250);
    expect(posted().samples[0]).not.toHaveProperty('first_token_paint_ms');
    expect(posted().samples[0]).not.toHaveProperty('jank_count');
  });

  it('flushes a completed run still in its paint grace period on pagehide', () => {
    start();
    finishRun('run');
    windowMock.dispatchEvent(new Event('pagehide'));
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(posted().samples[0]).not.toHaveProperty('first_token_paint_ms');
  });

  it('batches with one in flight per destination, a 32-sample queue, and auth isolation', async () => {
    let release!: (response: Response) => void;
    fetchMock.mockImplementationOnce(() => new Promise((resolve) => { release = resolve; }));
    function done(id: string, destination?: string) {
      start(id, 'thread', destination);
      scheduleFirstPaint(id, element(), () => true);
      finishRun(id);
      paintFrame();
      return vi.advanceTimersByTimeAsync(0);
    }
    for (let i = 0; i < 42; i++) await done(String(i));
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(posted().samples).toHaveLength(8);
    await done('other', '/p/other');
    windowMock.dispatchEvent(new Event('pagehide'));
    expect(fetchMock).toHaveBeenCalledOnce(); // global queue is already full
    release(new Response(null, { status: 204 }));
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetchMock).toHaveBeenCalledTimes(5);
    expect(fetchMock.mock.calls.map((_, index) => posted(index).samples.length)).toEqual([8, 8, 8, 8, 8]);

    await done('old');
    resetQueueForAuthChange();
    start('new', 'thread', base, 'new-token');
    finishRun('new');
    await vi.advanceTimersByTimeAsync(1250);
    expect(posted(5).samples.map((sample) => sample.run_id)).toEqual(['new']);
    expect(fetchMock.mock.calls[5][1]?.headers).toMatchObject({ Authorization: 'Bearer new-token' });
  });

  it('keeps each payload within 16 KiB and drops cancelled runs', async () => {
    const oversize = 'a'.repeat(20_000);
    start('large', oversize);
    finishRun('large');
    start('cancelled');
    cancelRun('cancelled');
    start('send');
    finishRun('send');
    await vi.advanceTimersByTimeAsync(1250);
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(posted().samples.map((sample) => sample.run_id)).toEqual(['send']);
    expect(new TextEncoder().encode(String(fetchMock.mock.calls[0][1]?.body)).length).toBeLessThanOrEqual(16_384);
  });
});
