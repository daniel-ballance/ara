/**
 * RFC 6901 JSON-pointer diffing and application for Canvas data models (`{ patch, deletes }`),
 * shared by the always-loaded Canvas reducer and the lazy co-driving `DraftSyncQueue`
 * (`canvasCoDrive.ts`, which re-exports the public helpers unchanged).
 */
import { clonePlain } from '../a2ui/pointers';

/** Path-level data-model change set: JSON `null` values stay in `patch`; removed keys go to `deletes`. */
export interface DataModelDiff {
  patch: Record<string, unknown>;
  deletes: string[];
}

export type JsonRecord = Record<string, unknown>;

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

export function splitPointer(ptr: string): string[] {
  if (ptr === '') return [];
  return ptr
    .slice(1)
    .split('/')
    .map((seg) => seg.replace(/~1/g, '/').replace(/~0/g, '~'));
}

export function isDescendantPointer(ptr: string, ancestor: string): boolean {
  return ptr.startsWith(`${ancestor}/`);
}

export function cloneJson<T>(value: T): T {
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

export function isEmptyDiff(diff: DataModelDiff): boolean {
  return diff.deletes.length === 0 && Object.keys(diff.patch).length === 0;
}

const ARRAY_INDEX = /^(?:0|[1-9]\d*)$/;

/** Canonical RFC 6901 array index into `arr`, or `null` when malformed / out of bounds. */
function arrayIndex(arr: unknown[], seg: string): number | null {
  if (!ARRAY_INDEX.test(seg)) return null;
  const index = Number(seg);
  return index < arr.length ? index : null;
}

export function isContainer(value: unknown): value is JsonRecord | unknown[] {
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
export function writeAt(root: JsonRecord, segs: string[], value: unknown): void {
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

export function removeAt(root: JsonRecord, segs: string[]): void {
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
