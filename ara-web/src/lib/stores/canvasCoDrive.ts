/**
 * Modular helpers for Canvas co-driving:
 * - Path-level JSON-pointer diffing for debounced user draft sync
 * - Live agent/user tool activity & confirmation state types
 * - URL query overrides (`?layout=canvas-first&canvas=<name>`)
 */

import type { A2UIActionMessage } from '../a2ui';
import type { CanvasActivityEvent, ToolConfirmationPayload } from '../types';

export interface CanvasActivityEntry extends CanvasActivityEvent {
  updatedAtMs: number;
}

export interface PendingToolConfirmation {
  projectId: string;
  threadId: string;
  instanceId: string;
  actionMsg: A2UIActionMessage;
  confirmation: ToolConfirmationPayload;
}

function isPlainRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function escapePointerSegment(seg: string): string {
  return seg.replace(/~/g, '~0').replace(/\//g, '~1');
}

function sameJsonValue(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, i) => sameJsonValue(item, b[i]));
  }
  if (!isPlainRecord(a) || !isPlainRecord(b)) return false;
  const keys = Object.keys(a);
  return (
    keys.length === Object.keys(b).length &&
    keys.every((k) => Object.hasOwn(b, k) && sameJsonValue(a[k], b[k]))
  );
}

/**
 * Compute minimal RFC 6901 JSON-pointer leaf changes from `prev` to `next`.
 * Leaves unchanged sibling keys untouched so concurrent agent updates never collide.
 */
export function diffDataModelPaths(
  prev: Record<string, unknown> | undefined,
  next: Record<string, unknown>,
  prefix = '',
  out: Record<string, unknown> = {},
): Record<string, unknown> {
  const prevObj = isPlainRecord(prev) ? prev : {};
  for (const [key, nextVal] of Object.entries(next)) {
    if (key === '__proto__' || key === 'constructor' || key === 'prototype') continue;
    const ptr = `${prefix}/${escapePointerSegment(key)}`;
    const prevVal = prevObj[key];
    if (sameJsonValue(prevVal, nextVal)) continue;
    if (isPlainRecord(prevVal) && isPlainRecord(nextVal)) {
      diffDataModelPaths(prevVal, nextVal, ptr, out);
    } else {
      out[ptr] = nextVal;
    }
  }
  return out;
}

interface PendingDraftEntry {
  projectId: string;
  threadId: string;
  instanceId: string;
  patch: Record<string, unknown>;
  timer: ReturnType<typeof setTimeout> | null;
}

export class DraftSyncQueue {
  private entries = new Map<string, PendingDraftEntry>();
  private readonly delayMs: number;
  private readonly sendPatch: (
    projectId: string,
    threadId: string,
    instanceId: string,
    patch: Record<string, unknown>,
  ) => Promise<void>;

  constructor(
    sendPatch: (
      projectId: string,
      threadId: string,
      instanceId: string,
      patch: Record<string, unknown>,
    ) => Promise<void>,
    delayMs = 400,
  ) {
    this.sendPatch = sendPatch;
    this.delayMs = delayMs;
  }

  enqueue(
    projectId: string,
    threadId: string,
    instanceId: string,
    patch: Record<string, unknown>,
  ): void {
    if (Object.keys(patch).length === 0) return;
    const key = `${projectId}:${threadId}:${instanceId}`;
    const existing = this.entries.get(key);
    if (existing) {
      Object.assign(existing.patch, patch);
      if (existing.timer) clearTimeout(existing.timer);
      existing.timer = setTimeout(() => {
        void this.flushKey(key);
      }, this.delayMs);
      return;
    }
    const entry: PendingDraftEntry = {
      projectId,
      threadId,
      instanceId,
      patch: { ...patch },
      timer: null,
    };
    entry.timer = setTimeout(() => {
      void this.flushKey(key);
    }, this.delayMs);
    this.entries.set(key, entry);
  }

  async flush(instanceId?: string): Promise<void> {
    const keys = [...this.entries.keys()].filter((k) =>
      instanceId ? k.endsWith(`:${instanceId}`) : true,
    );
    await Promise.all(keys.map((k) => this.flushKey(k)));
  }

  clear(): void {
    for (const entry of this.entries.values()) {
      if (entry.timer) clearTimeout(entry.timer);
    }
    this.entries.clear();
  }

  private async flushKey(key: string): Promise<void> {
    const entry = this.entries.get(key);
    if (!entry) return;
    if (entry.timer) clearTimeout(entry.timer);
    this.entries.delete(key);
    if (Object.keys(entry.patch).length === 0) return;
    try {
      await this.sendPatch(entry.projectId, entry.threadId, entry.instanceId, entry.patch);
    } catch {
      // Best-effort draft sync; explicit action/send carries full dataModel as fallback.
    }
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
