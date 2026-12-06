/**
 * Modular helpers for Canvas co-driving:
 * - RFC 6901 JSON-pointer diffing (`{ patch, deletes }`) for debounced user draft sync
 * - `DraftSyncQueue`: per-`(threadKey, instanceId)` serialized, acknowledged draft sends
 * - Live agent/user tool activity entry type
 * - URL query overrides (`?layout=canvas-first&canvas=<name>`)
 */

import { clonePlain } from '../a2ui/pointers';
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
  // Never `structuredClone`: values may be Svelte `$state` proxies (DataCloneError).
  return value === undefined ? value : clonePlain(value);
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

/** Above this many element-level paths an equal-length array edit is sent as one whole-array write. */
const MAX_ARRAY_ELEMENT_PATHS = 16;

function diffValue(prevVal: unknown, nextVal: unknown, ptr: string, out: DataModelDiff): void {
  if (isPlainRecord(prevVal) && isPlainRecord(nextVal)) {
    diffInto(prevVal, nextVal, ptr, out);
    return;
  }
  // Equal-length arrays diff element-by-element (`/items/0/name`) so editing one row's field never
  // overwrites a concurrent edit to a sibling row/field; length changes replace the whole array.
  if (Array.isArray(prevVal) && Array.isArray(nextVal) && prevVal.length === nextVal.length) {
    const sub: DataModelDiff = { patch: {}, deletes: [] };
    nextVal.forEach((item, i) => {
      if (!sameJsonValue(prevVal[i], item)) diffValue(prevVal[i], item, `${ptr}/${i}`, sub);
    });
    if (Object.keys(sub.patch).length + sub.deletes.length <= MAX_ARRAY_ELEMENT_PATHS) {
      Object.assign(out.patch, sub.patch);
      out.deletes.push(...sub.deletes);
      return;
    }
  }
  out.patch[ptr] = nextVal;
}

function diffInto(prev: JsonRecord, next: JsonRecord, prefix: string, out: DataModelDiff): void {
  for (const [key, nextVal] of Object.entries(next)) {
    if (UNSAFE_KEYS.has(key) || nextVal === undefined) continue;
    const ptr = `${prefix}/${escapePointerSegment(key)}`;
    const present = hasKey(prev, key);
    const prevVal = present ? prev[key] : undefined;
    if (present && sameJsonValue(prevVal, nextVal)) continue;
    if (present) diffValue(prevVal, nextVal, ptr, out);
    else out.patch[ptr] = nextVal;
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

const ARRAY_INDEX = /^(?:0|[1-9]\d*)$/;

/** Canonical RFC 6901 array index into `arr`, or `null` when malformed / out of bounds. */
function arrayIndex(arr: unknown[], seg: string): number | null {
  if (!ARRAY_INDEX.test(seg)) return null;
  const index = Number(seg);
  return index < arr.length ? index : null;
}

function isContainer(value: unknown): value is JsonRecord | unknown[] {
  return isPlainRecord(value) || Array.isArray(value);
}

function readAt(root: unknown, segs: string[]): { found: boolean; value: unknown } {
  let cur: unknown = root;
  for (const seg of segs) {
    if (Array.isArray(cur)) {
      const index = arrayIndex(cur, seg);
      if (index === null) return { found: false, value: undefined };
      cur = cur[index];
    } else if (isPlainRecord(cur) && !UNSAFE_KEYS.has(seg) && hasKey(cur, seg)) {
      cur = cur[seg];
    } else {
      return { found: false, value: undefined };
    }
  }
  return { found: true, value: cur };
}

/** Assign `value` at `segs`, creating missing object parents; never invents or grows array slots. */
function writeAt(root: JsonRecord, segs: string[], value: unknown): void {
  if (segs.length === 0 || segs.some((seg) => UNSAFE_KEYS.has(seg))) return;
  let cur: JsonRecord | unknown[] = root;
  for (const seg of segs.slice(0, -1)) {
    if (Array.isArray(cur)) {
      const index = arrayIndex(cur, seg);
      if (index === null || !isContainer(cur[index])) return;
      cur = cur[index] as JsonRecord | unknown[];
      continue;
    }
    if (!isContainer(cur[seg])) cur[seg] = {};
    cur = cur[seg] as JsonRecord | unknown[];
  }
  const leaf = segs[segs.length - 1];
  if (Array.isArray(cur)) {
    const index = arrayIndex(cur, leaf);
    if (index !== null) cur[index] = cloneJson(value);
    return;
  }
  cur[leaf] = cloneJson(value);
}

function removeAt(root: JsonRecord, segs: string[]): void {
  if (segs.length === 0 || UNSAFE_KEYS.has(segs[segs.length - 1])) return;
  const parent = readAt(root, segs.slice(0, -1));
  const leaf = segs[segs.length - 1];
  if (parent.found && Array.isArray(parent.value)) {
    const index = arrayIndex(parent.value, leaf);
    if (index !== null) parent.value.splice(index, 1);
  } else if (parent.found && isPlainRecord(parent.value)) {
    delete parent.value[leaf];
  }
}

const byDepth = (a: string, b: string) => splitPointer(a).length - splitPointer(b).length;

/** Apply a `{ patch, deletes }` diff to a clone of `base` (parent paths before children). */
export function applyDataModelDiff(base: JsonRecord | undefined, diff: DataModelDiff): JsonRecord {
  const root: JsonRecord = isPlainRecord(base) ? cloneJson(base) : {};
  for (const ptr of [...diff.deletes].sort(byDepth)) removeAt(root, splitPointer(ptr));
  for (const ptr of Object.keys(diff.patch).sort(byDepth)) writeAt(root, splitPointer(ptr), diff.patch[ptr]);
  return root;
}

/**
 * Re-apply locally dirty paths from `local` on top of authoritative `incoming` (parents first).
 * Paths absent in `local` are removed from the result.
 */
export function overlayDirtyPaths(incoming: JsonRecord, local: JsonRecord, ptrs: string[]): JsonRecord {
  const root = cloneJson(incoming);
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
    const parentIsContainer = parentOp.kind === 'set' && isContainer(parentOp.value);
    // Deleting beneath a deleted or scalar ancestor is a no-op when applied sequentially.
    if (op.kind === 'delete' && !parentIsContainer) continue;
    const rel = splitPointer(ptr.slice(ancestor.length));
    const holder: JsonRecord = { v: parentIsContainer && parentOp.kind === 'set' ? parentOp.value : {} };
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

/**
 * How a failed send is handled: `retry` re-queues it with bounded exponential backoff (then holds),
 * `hold` re-queues it without a timer (sent with the next edit/flush), `drop` discards it via `onError`.
 */
export type DraftFailureDisposition = 'retry' | 'hold' | 'drop';

export interface DraftSyncOptions {
  delayMs?: number;
  /** Called synchronously when a batch is snapshotted for sending (before the network call). */
  onSend?: (target: DraftTarget, mutation: DraftMutation) => void;
  onAck?: (target: DraftTarget, mutation: DraftMutation) => void;
  /** The batch was permanently dropped (`drop` disposition): callers must roll back its pointers. */
  onError?: (target: DraftTarget, mutation: DraftMutation, error: unknown) => void;
  /** The batch went back into the pending queue (its pointers are unsent again). */
  onRequeue?: (target: DraftTarget, mutation: DraftMutation, error: unknown, info: { willRetry: boolean }) => void;
  classifyError?: (error: unknown) => DraftFailureDisposition;
  maxRetries?: number;
  retryBaseDelayMs?: number;
  makeMutationId?: () => string;
}

interface DraftSlot {
  target: DraftTarget;
  ops: Map<string, DraftOp>;
  timer: ReturnType<typeof setTimeout> | null;
  tail: Promise<void> | null;
  failures: number;
}

const MAX_RETRY_DELAY_MS = 30_000;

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
      slot = { target, ops: new Map(), timer: null, tail: null, failures: 0 };
      byInstance.set(target.instanceId, slot);
    }
    slot.target = target;
    slot.failures = 0; // A fresh user edit restarts the bounded retry budget.
    mergeDiffInto(slot.ops, diff);
    this.arm(slot, this.delayMs);
  }

  private arm(slot: DraftSlot, delayMs: number): void {
    if (slot.timer) clearTimeout(slot.timer);
    slot.timer = setTimeout(() => {
      slot.timer = null;
      void this.dispatch(slot);
    }, delayMs);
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
    const run = (slot.tail ?? Promise.resolve()).then(() => this.sendOne(slot, target, mutation));
    slot.tail = run;
    void run.then(() => {
      if (slot.tail !== run) return;
      slot.tail = null;
      this.prune(slot);
    });
    return run;
  }

  private async sendOne(slot: DraftSlot, target: DraftTarget, mutation: DraftMutation): Promise<void> {
    try {
      await this.sendPatch(target, mutation);
    } catch (error) {
      this.handleFailure(slot, target, mutation, error);
      return;
    }
    slot.failures = 0;
    this.options.onAck?.(target, mutation);
  }

  private handleFailure(slot: DraftSlot, target: DraftTarget, mutation: DraftMutation, error: unknown): void {
    const disposition = this.options.classifyError?.(error) ?? 'drop';
    if (disposition === 'drop') {
      this.options.onError?.(target, mutation, error);
      return;
    }
    // Re-queue BENEATH newer pending edits: the failed batch is older, so later ops still win.
    const merged = new Map<string, DraftOp>();
    mergeDiffInto(merged, mutation);
    mergeDiffInto(merged, opsToDiff(slot.ops));
    slot.ops = merged;
    slot.failures += 1;
    const willRetry = disposition === 'retry' && slot.failures <= (this.options.maxRetries ?? 4);
    this.options.onRequeue?.(target, mutation, error, { willRetry });
    if (!willRetry) {
      if (slot.timer) clearTimeout(slot.timer);
      slot.timer = null;
      return;
    }
    const base = this.options.retryBaseDelayMs ?? 1000;
    this.arm(slot, Math.min(base * 2 ** (slot.failures - 1), MAX_RETRY_DELAY_MS));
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
