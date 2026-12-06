import { clonePlain } from '@ara/ui/a2ui/pointers';
import { SURFACE_ACTION_PREFIX, SURFACE_ACTION_SUFFIX } from '../protocol';
import type { CanvasCommitValue, CanvasLayout, CanvasPage, SurfaceRecord, ThreadSurfacesProjection } from '../types';
import { diffDataModelPaths, diffPaths, overlayDirtyPaths, type DataModelDiff } from './canvasDiff';

/** Locally edited JSON pointers → `clientMutationId` carrying them (`null` = not yet sent/acknowledged). */
type DirtyPaths = Record<string, string | null>;

export interface CanvasSliceState {
  canvasRev: number;
  canvasNeedsResync: boolean;
  canvasDraftBaselines: Record<string, Record<string, unknown>>;
  canvasDraftDirty: Record<string, DirtyPaths>;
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
    canvasDraftDirty: {},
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
    slice.canvasDraftDirty = {};
    slice.canvasLayout = normalizeCanvasLayout(null);
    slice.surfacesById = {};
    return;
  }
  if (!Number.isSafeInteger(proj.canvasRev) || proj.canvasRev < slice.canvasRev) return;
  const map: Record<string, SurfaceRecord> = {};
  const baselines: CanvasSliceState["canvasDraftBaselines"] = {};
  const dirty: CanvasSliceState['canvasDraftDirty'] = {};
  for (const rec of proj.surfaces ?? []) {
    if (rec && typeof rec.instanceId === 'string') {
      map[rec.instanceId] = mergeCanvasRecord(slice, rec, { baselines, dirty });
    }
  }
  slice.canvasRev = typeof proj.canvasRev === 'number' ? proj.canvasRev : 0;
  slice.canvasLayout = normalizeCanvasLayout(proj.layout);
  slice.surfacesById = map;
  slice.canvasDraftBaselines = baselines;
  slice.canvasDraftDirty = dirty;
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

/**
 * Apply a local user edit as a draft: records a server baseline, marks every changed JSON pointer
 * dirty (unsent), and returns the `{ patch, deletes }` diff to enqueue for draft sync.
 */
export function updateCanvasDraft(
  slice: CanvasSliceState, instanceId: string, dataModel: Record<string, unknown>,
): DataModelDiff {
  const rec = slice.surfacesById[instanceId];
  if (!rec || rec.placement === 'removed' || rec.payload.kind !== 'a2ui') return { patch: {}, deletes: [] };
  const diff = diffDataModelPaths(rec.payload.dataModel ?? {}, dataModel);
  if (!Object.hasOwn(slice.canvasDraftBaselines, instanceId)) {
    slice.canvasDraftBaselines[instanceId] = rec.payload.dataModel ?? {};
  }
  const paths = diffPaths(diff);
  if (paths.length > 0) {
    const dirty = (slice.canvasDraftDirty[instanceId] ??= {});
    for (const ptr of paths) dirty[ptr] = null;
  }
  slice.surfacesById[instanceId] = { ...rec, payload: { ...rec.payload, dataModel } };
  return diff;
}

/** Tag unsent dirty pointers covered by a draft batch with its `clientMutationId`. */
export function markCanvasDraftSent(
  slice: CanvasSliceState, instanceId: string, clientMutationId: string, sentPaths: string[],
): void {
  const dirty = slice.canvasDraftDirty[instanceId];
  if (!dirty) return;
  for (const ptr of Object.keys(dirty)) {
    if (dirty[ptr] !== null) continue;
    if (sentPaths.some((sent) => ptr === sent || ptr.startsWith(`${sent}/`))) dirty[ptr] = clientMutationId;
  }
}

/** Server acknowledged `clientMutationId`: only the pointers it carried stop being locally dirty. */
export function acknowledgeCanvasDraftMutation(
  slice: CanvasSliceState, instanceId: string, clientMutationId: string,
): void {
  const dirty = slice.canvasDraftDirty[instanceId];
  if (!dirty) return;
  for (const ptr of Object.keys(dirty)) {
    if (dirty[ptr] === clientMutationId) delete dirty[ptr];
  }
  if (Object.keys(dirty).length === 0) delete slice.canvasDraftDirty[instanceId];
}

/** A draft batch failed: keep its pointers dirty (unsent) so local edits are never silently dropped. */
export function releaseCanvasDraftMutation(
  slice: CanvasSliceState, instanceId: string, clientMutationId: string,
): void {
  const dirty = slice.canvasDraftDirty[instanceId];
  if (!dirty) return;
  for (const ptr of Object.keys(dirty)) {
    if (dirty[ptr] === clientMutationId) dirty[ptr] = null;
  }
}

/**
 * The server permanently rejected a draft batch (4xx): stop treating its pointers as dirty and revert
 * them to the last known server values, so a stale local edit never masks future server/agent updates.
 */
export function rollbackCanvasDraftMutation(
  slice: CanvasSliceState, instanceId: string, clientMutationId: string,
): void {
  const dirty = slice.canvasDraftDirty[instanceId];
  if (!dirty) return;
  const failed = Object.keys(dirty).filter((ptr) => dirty[ptr] === clientMutationId);
  for (const ptr of failed) delete dirty[ptr];
  const rec = slice.surfacesById[instanceId];
  const baseline = slice.canvasDraftBaselines[instanceId];
  if (failed.length > 0 && baseline && rec?.payload.kind === 'a2ui') {
    const reverted = overlayDirtyPaths(rec.payload.dataModel ?? {}, baseline, failed);
    slice.surfacesById[instanceId] = { ...rec, payload: { ...rec.payload, dataModel: reverted } };
  }
  if (Object.keys(dirty).length === 0) {
    delete slice.canvasDraftDirty[instanceId];
    delete slice.canvasDraftBaselines[instanceId];
  }
}

/** An explicit surface action carried the full local data model: every current edit is submitted. */
export function markCanvasDraftSubmitted(slice: CanvasSliceState, instanceId: string): void {
  delete slice.canvasDraftDirty[instanceId];
}

function rebaseDraft(
  local: Record<string, unknown>,
  incoming: Record<string, unknown>,
  dirty: DirtyPaths | undefined,
): Record<string, unknown> | null {
  const ptrs = dirty ? Object.keys(dirty) : [];
  return ptrs.length > 0 ? overlayDirtyPaths(incoming, local, ptrs) : null;
}

/**
 * Adopt an authoritative server data model (e.g. a surface-action handler result) while re-applying
 * only still-dirty local pointers on top, so newer unacknowledged edits survive.
 */
export function rebaseCanvasDraft(
  slice: CanvasSliceState, instanceId: string, incoming: Record<string, unknown>,
): void {
  const rec = slice.surfacesById[instanceId];
  if (!rec || rec.placement === 'removed' || rec.payload.kind !== 'a2ui') return;
  const merged = rebaseDraft(rec.payload.dataModel ?? {}, incoming, slice.canvasDraftDirty[instanceId]);
  if (merged) {
    slice.canvasDraftBaselines[instanceId] = incoming;
  } else {
    delete slice.canvasDraftBaselines[instanceId];
    delete slice.canvasDraftDirty[instanceId];
  }
  slice.surfacesById[instanceId] = { ...rec, payload: { ...rec.payload, dataModel: merged ?? incoming } };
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

interface DraftBookkeeping {
  baselines: CanvasSliceState['canvasDraftBaselines'];
  dirty: CanvasSliceState['canvasDraftDirty'];
}

function mergeCanvasRecord(
  slice: CanvasSliceState,
  rec: SurfaceRecord,
  out: DraftBookkeeping,
  authoritativeUserUpdate = false,
): SurfaceRecord {
  // `rec` / its data model may be Svelte `$state` proxies: `structuredClone` would throw.
  const next = clonePlain(rec);
  const id = rec.instanceId;
  const previous = slice.surfacesById[id];
  const baseline = slice.canvasDraftBaselines[id];
  const dirty = slice.canvasDraftDirty[id];
  const dropDraft = () => {
    delete out.baselines[id];
    delete out.dirty[id];
    return next;
  };
  if (
    !baseline
    || previous?.payload.kind !== 'a2ui'
    || next.placement === 'removed'
    || next.payload.kind !== 'a2ui'
  ) {
    return dropDraft();
  }
  const incoming = next.payload.dataModel ?? {};
  const local = previous.payload.dataModel ?? {};
  if (authoritativeUserUpdate) {
    // User-triggered updates (handlers, other clients, our acknowledged patches) are authoritative
    // except for pointers still dirty locally (unsent or unacknowledged edits).
    const rebased = rebaseDraft(local, incoming, dirty);
    if (!rebased) return dropDraft();
    out.baselines[id] = incoming;
    out.dirty[id] = { ...dirty };
    next.payload.dataModel = rebased;
    return next;
  }
  out.baselines[id] = incoming;
  if (dirty) out.dirty[id] = { ...dirty };
  next.payload.dataModel = previous.contentRev === next.contentRev
    ? local
    : mergeDraft(baseline, local, incoming) as Record<string, unknown>;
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
  const out: DraftBookkeeping = { baselines: { ...slice.canvasDraftBaselines }, dirty: { ...slice.canvasDraftDirty } };
  const userUpdate = commit.op === 'update' && commit.actor === 'user';
  const changed = Array.isArray(commit.surfaces) ? [...commit.surfaces] : [];
  if (commit.surface) changed.unshift(commit.surface);
  for (const rec of changed) {
    if (rec && typeof rec.instanceId === 'string') {
      nextMap[rec.instanceId] = mergeCanvasRecord(slice, rec, out, userUpdate);
    }
  }
  slice.surfacesById = nextMap;
  slice.canvasDraftBaselines = out.baselines;
  slice.canvasDraftDirty = out.dirty;
  if (commit.layout) {
    slice.canvasLayout = normalizeCanvasLayout(commit.layout);
  }
  slice.canvasRev = commit.canvasRev;
  return slice.canvasNeedsResync ? 'gap' : 'applied';
}
