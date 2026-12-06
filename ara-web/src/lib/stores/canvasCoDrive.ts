/**
 * Modular helpers for Canvas co-driving:
 * - RFC 6901 JSON-pointer diffing (`{ patch, deletes }`) for debounced user draft sync
 * - `DraftSyncQueue`: per-`(threadKey, instanceId)` serialized, acknowledged draft sends
 * - Live agent/user tool activity entry type
 * - URL query overrides (`?layout=canvas-first&canvas=<name>`)
 */

import type { CanvasActivityEvent } from '../types';

export interface CanvasActivityEntry extends CanvasActivityEvent {
  updatedAtMs: number;
}

/** Path-level data-model change set: JSON `null` values stay in `patch`; removed keys go to `deletes`. */
export interface DataModelDiff {
  patch: Record<string, unknown>;
  deletes: string[];
}

type JsonRecord = Record<string, unknown>;

const UNSAFE_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

function isPlainRecord(value: unknown): value is JsonRecord {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function hasKey(obj: JsonRecord, key: string): boolean {
  return Object.hasOwn(obj, key) && obj[key] !== undefined;
}

function escapePointerSegment(seg: string): string {
  return seg.replace(/~/g, '~0').replace(/\//g, '~1');
}

function splitPointer(ptr: string): string[] {
  if (ptr === '') return [];
  return ptr
    .slice(1)
    .split('/')
    .map((seg) => seg.replace(/~1/g, '/').replace(/~0/g, '~'));
}

function isDescendantPointer(ptr: string, ancestor: string): boolean {
  return ptr.startsWith(`${ancestor}/`);
}

function cloneJson<T>(value: T): T {
  return value === undefined ? value : structuredClone(value);
}

function sameJsonValue(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, i) => sameJsonValue(item, b[i]));
  }
  if (!isPlainRecord(a) || !isPlainRecord(b)) return false;
  const keys = Object.keys(a).filter((k) => a[k] !== undefined);
  return (
    keys.length === Object.keys(b).filter((k) => b[k] !== undefined).length &&
    keys.every((k) => hasKey(b, k) && sameJsonValue(a[k], b[k]))
  );
}

function diffInto(prev: JsonRecord, next: JsonRecord, prefix: string, out: DataModelDiff): void {
  for (const [key, nextVal] of Object.entries(next)) {
    if (UNSAFE_KEYS.has(key) || nextVal === undefined) continue;
    const ptr = `${prefix}/${escapePointerSegment(key)}`;
    const present = hasKey(prev, key);
    const prevVal = present ? prev[key] : undefined;
    if (present && sameJsonValue(prevVal, nextVal)) continue;
    if (present && isPlainRecord(prevVal) && isPlainRecord(nextVal)) {
      diffInto(prevVal, nextVal, ptr, out);
    } else {
      out.patch[ptr] = nextVal;
    }
  }
  for (const key of Object.keys(prev)) {
    if (UNSAFE_KEYS.has(key) || !hasKey(prev, key) || hasKey(next, key)) continue;
    out.deletes.push(`${prefix}/${escapePointerSegment(key)}`);
  }
}

/**
 * Compute minimal RFC 6901 JSON-pointer changes from `prev` to `next`.
 * Unchanged sibling keys are untouched so concurrent agent updates never collide; keys removed
 * from `next` (including nested keys of objects cleared to `{}`) are listed in `deletes`.
 * Paths in `patch` and `deletes` never nest, so application order is irrelevant.
 */
export function diffDataModelPaths(
  prev: JsonRecord | undefined,
  next: JsonRecord,
): DataModelDiff {
  const out: DataModelDiff = { patch: {}, deletes: [] };
  diffInto(isPlainRecord(prev) ? prev : {}, isPlainRecord(next) ? next : {}, '', out);
  return out;
}

function isEmptyDiff(diff: DataModelDiff): boolean {
  return diff.deletes.length === 0 && Object.keys(diff.patch).length === 0;
}

function readAt(root: unknown, segs: string[]): { found: boolean; value: unknown } {
  let cur: unknown = root;
  for (const seg of segs) {
    if (!isPlainRecord(cur) || UNSAFE_KEYS.has(seg) || !hasKey(cur, seg)) return { found: false, value: undefined };
    cur = cur[seg];
  }
  return { found: true, value: cur };
}

function writeAt(root: JsonRecord, segs: string[], value: unknown): void {
  if (segs.length === 0 || segs.some((seg) => UNSAFE_KEYS.has(seg))) return;
  let cur = root;
  for (const seg of segs.slice(0, -1)) {
    if (!isPlainRecord(cur[seg])) cur[seg] = {};
    cur = cur[seg] as JsonRecord;
  }
  cur[segs[segs.length - 1]] = cloneJson(value);
}

function removeAt(root: JsonRecord, segs: string[]): void {
  if (segs.length === 0 || UNSAFE_KEYS.has(segs[segs.length - 1])) return;
  const parent = readAt(root, segs.slice(0, -1));
  if (parent.found && isPlainRecord(parent.value)) delete parent.value[segs[segs.length - 1]];
}

const byDepth = (a: string, b: string) => splitPointer(a).length - splitPointer(b).length;

/** Apply a `{ patch, deletes }` diff to a clone of `base` (parent paths before children). */
export function applyDataModelDiff(base: JsonRecord | undefined, diff: DataModelDiff): JsonRecord {
  const root: JsonRecord = isPlainRecord(base) ? structuredClone(base) : {};
  for (const ptr of [...diff.deletes].sort(byDepth)) removeAt(root, splitPointer(ptr));
  for (const ptr of Object.keys(diff.patch).sort(byDepth)) writeAt(root, splitPointer(ptr), diff.patch[ptr]);
  return root;
}

/**
 * Re-apply locally dirty paths from `local` on top of authoritative `incoming` (parents first).
 * Paths absent in `local` are removed from the result.
 */
export function overlayDirtyPaths(incoming: JsonRecord, local: JsonRecord, ptrs: string[]): JsonRecord {
  const root = structuredClone(incoming);
  for (const ptr of [...ptrs].sort(byDepth)) {
    const segs = splitPointer(ptr);
    const hit = readAt(local, segs);
    if (hit.found) writeAt(root, segs, hit.value);
    else removeAt(root, segs);
  }
  return root;
}

/** Every pointer touched by a diff (for dirty-path bookkeeping). */
export function diffPaths(diff: DataModelDiff): string[] {
  return [...Object.keys(diff.patch), ...diff.deletes];
}

type DraftOp = { kind: 'set'; value: unknown } | { kind: 'delete' };

/**
 * Fold `diff` into an ordered op map so that applying the merged result once equals applying the
 * previous ops followed by `diff` (child ops fold into an existing ancestor op; no nesting survives).
 */
function mergeDiffInto(ops: Map<string, DraftOp>, diff: DataModelDiff): void {
  const incoming: Array<[string, DraftOp]> = [
    ...diff.deletes.map((ptr): [string, DraftOp] => [ptr, { kind: 'delete' }]),
    ...Object.entries(diff.patch).map(([ptr, value]): [string, DraftOp] => [ptr, { kind: 'set', value: cloneJson(value) }]),
  ];
  for (const [ptr, op] of incoming) {
    for (const existing of ops.keys()) {
      if (existing === ptr || isDescendantPointer(existing, ptr)) ops.delete(existing);
    }
    const ancestor = [...ops.keys()].find((existing) => isDescendantPointer(ptr, existing));
    if (ancestor === undefined) {
      ops.set(ptr, op);
      continue;
    }
    const parentOp = ops.get(ancestor) as DraftOp;
    const parentIsRecord = parentOp.kind === 'set' && isPlainRecord(parentOp.value);
    // Deleting beneath a deleted or scalar ancestor is a no-op when applied sequentially.
    if (op.kind === 'delete' && !parentIsRecord) continue;
    const rel = splitPointer(ptr.slice(ancestor.length));
    const holder: JsonRecord = { v: parentIsRecord && parentOp.kind === 'set' ? parentOp.value : {} };
    if (op.kind === 'set') writeAt(holder, ['v', ...rel], op.value);
    else removeAt(holder, ['v', ...rel]);
    ops.set(ancestor, { kind: 'set', value: holder.v });
  }
}

function opsToDiff(ops: Map<string, DraftOp>): DataModelDiff {
  const out: DataModelDiff = { patch: {}, deletes: [] };
  for (const [ptr, op] of ops) {
    if (op.kind === 'set') out.patch[ptr] = op.value;
    else out.deletes.push(ptr);
  }
  return out;
}

export interface DraftTarget {
  threadKey: string;
  projectId: string;
  threadId: string;
  instanceId: string;
}

export interface DraftMutation extends DataModelDiff {
  clientMutationId: string;
}

export interface DraftSyncOptions {
  delayMs?: number;
  /** Called synchronously when a batch is snapshotted for sending (before the network call). */
  onSend?: (target: DraftTarget, mutation: DraftMutation) => void;
  onAck?: (target: DraftTarget, mutation: DraftMutation) => void;
  onError?: (target: DraftTarget, mutation: DraftMutation, error: unknown) => void;
  makeMutationId?: () => string;
}

interface DraftSlot {
  target: DraftTarget;
  ops: Map<string, DraftOp>;
  timer: ReturnType<typeof setTimeout> | null;
  tail: Promise<void> | null;
}

let mutationCounter = 0;

function defaultMutationId(): string {
  const uuid = globalThis.crypto?.randomUUID?.();
  mutationCounter += 1;
  return uuid ?? `dm-${Date.now().toString(36)}-${mutationCounter.toString(36)}`;
}

/**
 * Debounced, per-surface serialized draft sync. Keys are strictly `(threadKey, instanceId)` so forked
 * threads sharing an `instanceId` never flush or merge into each other. Each key has at most one send
 * in flight; edits arriving mid-send are merged into the next batch instead of being lost.
 */
export class DraftSyncQueue {
  private slots = new Map<string, Map<string, DraftSlot>>();
  private readonly delayMs: number;

  constructor(
    private readonly sendPatch: (target: DraftTarget, mutation: DraftMutation) => Promise<unknown>,
    private readonly options: DraftSyncOptions = {},
  ) {
    this.delayMs = options.delayMs ?? 400;
  }

  enqueue(target: DraftTarget, diff: DataModelDiff): void {
    if (isEmptyDiff(diff)) return;
    let byInstance = this.slots.get(target.threadKey);
    if (!byInstance) {
      byInstance = new Map();
      this.slots.set(target.threadKey, byInstance);
    }
    let slot = byInstance.get(target.instanceId);
    if (!slot) {
      slot = { target, ops: new Map(), timer: null, tail: null };
      byInstance.set(target.instanceId, slot);
    }
    slot.target = target;
    mergeDiffInto(slot.ops, diff);
    if (slot.timer) clearTimeout(slot.timer);
    const armed = slot;
    slot.timer = setTimeout(() => {
      armed.timer = null;
      void this.dispatch(armed);
    }, this.delayMs);
  }

  /** Send any queued edits for exactly this surface and await every earlier send for it. */
  flush(threadKey: string, instanceId: string): Promise<void> {
    const slot = this.slots.get(threadKey)?.get(instanceId);
    return slot ? this.dispatch(slot) : Promise.resolve();
  }

  async flushAll(): Promise<void> {
    const all = [...this.slots.values()].flatMap((byInstance) => [...byInstance.values()]);
    await Promise.all(all.map((slot) => this.dispatch(slot)));
  }

  /** Drop queued (unsent) edits and timers. In-flight sends still settle and report via hooks. */
  clear(): void {
    for (const byInstance of this.slots.values()) {
      for (const slot of byInstance.values()) {
        if (slot.timer) clearTimeout(slot.timer);
        slot.timer = null;
        slot.ops = new Map();
      }
    }
    for (const [threadKey, byInstance] of this.slots) {
      for (const [instanceId, slot] of byInstance) {
        if (!slot.tail) byInstance.delete(instanceId);
      }
      if (byInstance.size === 0) this.slots.delete(threadKey);
    }
  }

  private dispatch(slot: DraftSlot): Promise<void> {
    if (slot.timer) {
      clearTimeout(slot.timer);
      slot.timer = null;
    }
    if (slot.ops.size === 0) return slot.tail ?? Promise.resolve();
    const mutation: DraftMutation = {
      ...opsToDiff(slot.ops),
      clientMutationId: (this.options.makeMutationId ?? defaultMutationId)(),
    };
    slot.ops = new Map();
    const target = slot.target;
    this.options.onSend?.(target, mutation);
    const run = (slot.tail ?? Promise.resolve()).then(() => this.sendOne(target, mutation));
    slot.tail = run;
    void run.then(() => {
      if (slot.tail !== run) return;
      slot.tail = null;
      this.prune(slot);
    });
    return run;
  }

  private async sendOne(target: DraftTarget, mutation: DraftMutation): Promise<void> {
    let failed = false;
    let error: unknown;
    try {
      await this.sendPatch(target, mutation);
    } catch (err) {
      failed = true;
      error = err;
    }
    if (failed) this.options.onError?.(target, mutation, error);
    else this.options.onAck?.(target, mutation);
  }

  private prune(slot: DraftSlot): void {
    if (slot.ops.size > 0 || slot.timer || slot.tail) return;
    const { threadKey, instanceId } = slot.target;
    const byInstance = this.slots.get(threadKey);
    if (byInstance?.get(instanceId) !== slot) return;
    byInstance.delete(instanceId);
    if (byInstance.size === 0) this.slots.delete(threadKey);
  }
}

export function parseWebLayoutOverrides(): {
  layout: 'chat-first' | 'canvas-first' | null;
  canvas: string | null;
} {
  if (typeof window === 'undefined') return { layout: null, canvas: null };
  try {
    const params = new URLSearchParams(window.location.search);
    const rawLayout = params.get('layout') || params.get('mode');
    const layout =
      rawLayout === 'canvas-first' || rawLayout === 'app'
        ? 'canvas-first'
        : rawLayout === 'chat-first' || rawLayout === 'chat'
          ? 'chat-first'
          : null;
    const rawCanvas = params.get('canvas')?.trim() || null;
    return { layout, canvas: rawCanvas };
  } catch {
    return { layout: null, canvas: null };
  }
}
