/**
 * Modular helpers for Canvas co-driving:
 * - RFC 6901 JSON-pointer diffing (`{ patch, deletes }`) for debounced user draft sync
 * - `DraftSyncQueue`: per-`(threadKey, instanceId)` serialized, acknowledged draft sends
 * - Live agent/user tool activity entry type
 * - URL query overrides (`?layout=canvas-first&canvas=<name>`)
 */

import type { CanvasActivityEvent } from '../types';
import {
  cloneJson, isContainer, isDescendantPointer, isEmptyDiff, removeAt, splitPointer, writeAt,
  type DataModelDiff, type JsonRecord,
} from './canvasDiff';

// Diff/pointer helpers live in `canvasDiff.ts` (always-loaded reducer path; `overlayDirtyPaths` is
// imported from there) and the layout query parser in `canvasLayoutOverrides.ts`. Re-exported here
// so co-drive callers and property tests keep their imports.
export { applyDataModelDiff, diffDataModelPaths, diffPaths, type DataModelDiff } from './canvasDiff';
export { parseWebLayoutOverrides } from './canvasLayoutOverrides';

export interface CanvasActivityEntry extends CanvasActivityEvent {
  updatedAtMs: number;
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
