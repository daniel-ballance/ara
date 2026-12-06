import { SURFACE_ACTION_PREFIX, SURFACE_ACTION_SUFFIX } from '../protocol';
import type { CanvasCommitValue, CanvasLayout, CanvasPage, SurfaceRecord, ThreadSurfacesProjection } from '../types';

export interface CanvasSliceState {
  canvasRev: number;
  canvasNeedsResync: boolean;
  canvasDraftBaselines: Record<string, Record<string, unknown>>;
  canvasLayout: CanvasLayout;
  surfacesById: Record<string, SurfaceRecord>;
}

function normalizeCanvasLayout(raw: CanvasLayout | null | undefined): CanvasLayout {
  if (!raw) {
    return {
      order: [],
      pages: [{ id: 'main', title: 'Main', order: [] }],
      layoutRev: 0,
      userArranged: false,
    };
  }
  const order = Array.isArray(raw.order) ? [...raw.order] : [];
  const rawPages = Array.isArray(raw.pages) ? raw.pages : [];
  const pages: CanvasPage[] =
    rawPages.length > 0
      ? rawPages
          .filter((p): p is CanvasPage => Boolean(p && typeof p.id === 'string'))
          .map((p) => ({
            id: p.id,
            title: typeof p.title === 'string' && p.title.trim() ? p.title : p.id,
            order: Array.isArray(p.order) ? [...p.order] : [],
          }))
      : [{ id: 'main', title: 'Main', order: [...order] }];
  const safePages = pages.length > 0 ? pages : [{ id: 'main', title: 'Main', order: [...order] }];
  return {
    order,
    pages: safePages,
    layoutRev: typeof raw.layoutRev === 'number' ? raw.layoutRev : 0,
    userArranged: Boolean(raw.userArranged),
  };
}

export function createEmptyCanvasSlice(): CanvasSliceState {
  return {
    canvasRev: 0,
    canvasNeedsResync: false,
    canvasDraftBaselines: {},
    canvasLayout: normalizeCanvasLayout(null),
    surfacesById: {},
  };
}

export function hydrateCanvasProjection(
  slice: CanvasSliceState,
  proj: ThreadSurfacesProjection | null | undefined,
): void {
  if (!proj) {
    slice.canvasRev = 0;
    slice.canvasNeedsResync = false;
    slice.canvasDraftBaselines = {};
    slice.canvasLayout = normalizeCanvasLayout(null);
    slice.surfacesById = {};
    return;
  }
  if (!Number.isSafeInteger(proj.canvasRev) || proj.canvasRev < slice.canvasRev) return;
  const map: Record<string, SurfaceRecord> = {};
  const baselines: CanvasSliceState["canvasDraftBaselines"] = {};
  for (const rec of proj.surfaces ?? []) {
    if (rec && typeof rec.instanceId === 'string') {
      map[rec.instanceId] = mergeCanvasRecord(slice, rec, baselines);
    }
  }
  slice.canvasRev = typeof proj.canvasRev === 'number' ? proj.canvasRev : 0;
  slice.canvasLayout = normalizeCanvasLayout(proj.layout);
  slice.surfacesById = map;
  slice.canvasDraftBaselines = baselines;
  slice.canvasNeedsResync = false;
}

/**
 * Apply an authoritative `ara.canvas.commit` event idempotently.
 * Returns `'applied'`, `'duplicate'` (already included in `canvasRev`), or `'gap'`
 * (caller should resync from `GET /threads/{id}/surfaces`).
 */

export interface ParsedSurfaceActionPrompt {
  instanceId: string;
  surfaceId: string;
  title: string;
  actionId: string;
  label: string;
  mode: 'turn' | 'steer';
}

export function parseSurfaceActionPrompt(content: string): ParsedSurfaceActionPrompt | null {
  if (!content.startsWith(SURFACE_ACTION_PREFIX)) return null;
  const header = content.split(/\r?\n/, 1)[0];
  if (!header.endsWith(SURFACE_ACTION_SUFFIX)) return null;
  const jsonPart = header.slice(SURFACE_ACTION_PREFIX.length, -SURFACE_ACTION_SUFFIX.length).trim();
  try {
    const parsed = JSON.parse(jsonPart) as Record<string, unknown>;
    if (!parsed || typeof parsed !== 'object') return null;
    const actionId = typeof parsed.actionId === 'string' ? parsed.actionId : '';
    const surfaceId = typeof parsed.surfaceId === 'string' ? parsed.surfaceId : '';
    if (!actionId && !surfaceId) return null;
    return {
      instanceId: typeof parsed.instanceId === 'string' ? parsed.instanceId : '',
      surfaceId,
      title: typeof parsed.title === 'string' && parsed.title ? parsed.title : surfaceId || 'Surface',
      actionId,
      label: typeof parsed.label === 'string' && parsed.label ? parsed.label : actionId || 'Action',
      mode: parsed.mode === 'steer' ? 'steer' : 'turn',
    };
  } catch {
    return null;
  }
}

export function updateCanvasDraft(
  slice: CanvasSliceState, instanceId: string, dataModel: Record<string, unknown>,
): void {
  const rec = slice.surfacesById[instanceId];
  if (!rec || rec.placement === 'removed' || rec.payload.kind !== 'a2ui') return;
  if (!Object.hasOwn(slice.canvasDraftBaselines, instanceId)) {
    slice.canvasDraftBaselines[instanceId] = rec.payload.dataModel ?? {};
  }
  slice.surfacesById[instanceId] = { ...rec, payload: { ...rec.payload, dataModel } };
}

function isJsonRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function sameJson(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((value, i) => sameJson(value, b[i]));
  }
  if (!isJsonRecord(a) || !isJsonRecord(b)) return false;
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length
    && keys.every((key) => Object.hasOwn(b, key) && sameJson(a[key], b[key]));
}

function mergeDraft(baseline: unknown, local: unknown, incoming: unknown): unknown {
  if (sameJson(baseline, incoming)) return local;
  if (isJsonRecord(baseline) && isJsonRecord(local) && isJsonRecord(incoming)) {
    const keys = new Set([...Object.keys(local), ...Object.keys(incoming)]);
    const entries = [];
    for (const key of keys) {
      const own = (obj: Record<string, unknown>) => Object.hasOwn(obj, key) ? obj[key] : undefined;
      const value = mergeDraft(own(baseline), own(local), own(incoming));
      if (value !== undefined) entries.push([key, value]);
    }
    return Object.fromEntries(entries);
  }
  if (Array.isArray(baseline) && Array.isArray(local) && Array.isArray(incoming)
      && baseline.length === local.length && baseline.length === incoming.length) {
    return incoming.map((value, i) => mergeDraft(baseline[i], local[i], value));
  }
  return incoming;
}

function mergeCanvasRecord(
  slice: CanvasSliceState,
  rec: SurfaceRecord,
  baselines: CanvasSliceState['canvasDraftBaselines'],
  replaceDraft = false,
): SurfaceRecord {
  const next = structuredClone(rec);
  const id = rec.instanceId;
  const previous = slice.surfacesById[id];
  const baseline = slice.canvasDraftBaselines[id];
  if (
    replaceDraft
    || !baseline
    || previous?.payload.kind !== 'a2ui'
    || next.placement === 'removed'
    || next.payload.kind !== 'a2ui'
  ) {
    delete baselines[id];
    return next;
  }
  const incoming = next.payload.dataModel ?? {};
  baselines[id] = incoming;
  next.payload.dataModel = previous.contentRev === next.contentRev
    ? previous.payload.dataModel ?? {}
    : mergeDraft(baseline, previous.payload.dataModel ?? {}, incoming) as Record<string, unknown>;
  return next;
}

export function applyCanvasCommit(
  slice: CanvasSliceState,
  commit: CanvasCommitValue,
): 'applied' | 'duplicate' | 'gap' {
  if (!Number.isSafeInteger(commit.canvasRev)) return 'duplicate';
  if (commit.canvasRev <= slice.canvasRev) return 'duplicate';
  slice.canvasNeedsResync ||= commit.canvasRev > slice.canvasRev + 1;
  const nextMap = { ...slice.surfacesById };
  const baselines = { ...slice.canvasDraftBaselines };
  const replaceDraft = commit.op === 'update' && commit.actor === 'user';
  const changed = Array.isArray(commit.surfaces) ? [...commit.surfaces] : [];
  if (commit.surface) changed.unshift(commit.surface);
  for (const rec of changed) {
    if (rec && typeof rec.instanceId === 'string') {
      nextMap[rec.instanceId] = mergeCanvasRecord(slice, rec, baselines, replaceDraft);
    }
  }
  slice.surfacesById = nextMap;
  slice.canvasDraftBaselines = baselines;
  if (commit.layout) {
    slice.canvasLayout = normalizeCanvasLayout(commit.layout);
  }
  slice.canvasRev = commit.canvasRev;
  return slice.canvasNeedsResync ? 'gap' : 'applied';
}
