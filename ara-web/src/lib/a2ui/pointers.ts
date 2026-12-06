export const DANGEROUS_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

export const MAX_ARRAY_INDEX = 10000;

export function isPlainObject(val: unknown): val is Record<string, unknown> {
  return typeof val === 'object' && val !== null && !Array.isArray(val);
}

/**
 * Pure JSON-value deep clone that safely unwraps Svelte 5 `$state` proxies
 * without hitting `structuredClone` DataCloneError exceptions. Only true cycles (a value nested
 * inside itself) collapse to `null`; shared, non-cyclic references are cloned at every occurrence.
 */
export function clonePlain<T>(val: T, ancestors = new WeakSet<object>()): T {
  if (val === null || typeof val !== 'object') return val;
  const obj = val as object;
  if (ancestors.has(obj)) return null as T;
  ancestors.add(obj);
  try {
    if (Array.isArray(val)) {
      return val.map((item) => clonePlain(item, ancestors)) as unknown as T;
    }
    const out: Record<string, unknown> = {};
    for (const key of Object.keys(val as Record<string, unknown>)) {
      if (DANGEROUS_KEYS.has(key)) continue;
      out[key] = clonePlain((val as Record<string, unknown>)[key], ancestors);
    }
    return out as T;
  } finally {
    ancestors.delete(obj);
  }
}

/**
 * Exact `structuredClone` for plain JSON, falling back to {@link clonePlain} when the value is (or
 * contains) a Svelte 5 `$state` proxy, which `structuredClone` rejects with `DataCloneError`.
 */
export function cloneJsonValue<T>(val: T): T {
  try {
    return structuredClone(val);
  } catch {
    return clonePlain(val);
  }
}

function unescapeSegment(seg: string): string {
  return seg.replace(/~1/g, '/').replace(/~0/g, '~');
}

export function normalizePointer(pointer: string, basePath = ''): string {
  const trimmed = pointer.trim();
  if (!trimmed || trimmed === '/') return '/';
  if (trimmed.startsWith('/')) return trimmed;
  const cleanBase = basePath.endsWith('/') ? basePath.slice(0, -1) : basePath;
  return `${cleanBase}/${trimmed}`.replace(/\/+/g, '/');
}

function pointerSegments(pointer: string, basePath = ''): string[] {
  const full = normalizePointer(pointer, basePath);
  if (full === '/') return [];
  return full
    .slice(1)
    .split('/')
    .map(unescapeSegment);
}

export function resolveJsonPointer(
  root: unknown,
  pointer: string,
  basePath = '',
): unknown {
  const segs = pointerSegments(pointer, basePath);
  let cur: unknown = root;
  for (const seg of segs) {
    if (DANGEROUS_KEYS.has(seg)) return undefined;
    if (Array.isArray(cur)) {
      if (!/^\d+$/.test(seg)) return undefined;
      const idx = Number(seg);
      if (!Number.isInteger(idx) || idx < 0 || idx >= cur.length) return undefined;
      cur = cur[idx];
    } else if (isPlainObject(cur)) {
      if (!Object.prototype.hasOwnProperty.call(cur, seg)) return undefined;
      cur = cur[seg];
    } else {
      return undefined;
    }
  }
  return cur;
}

export function setJsonPointer(
  root: Record<string, unknown>,
  pointer: string | undefined,
  value: unknown,
  basePath = '',
  deleteOnNull = false,
): Record<string, unknown> {
  const segs = pointerSegments(pointer ?? '/', basePath);
  if (segs.length === 0) {
    if (deleteOnNull && value === null) return {};
    return isPlainObject(value) ? clonePlain(value) : {};
  }
  const cloned = clonePlain(root);
  let cur: Record<string, unknown> | unknown[] = cloned;
  for (let i = 0; i < segs.length - 1; i++) {
    const seg = segs[i];
    if (DANGEROUS_KEYS.has(seg)) return cloned;
    const nextSeg = segs[i + 1];
    const nextIsIdx = /^\d+$/.test(nextSeg);
    if (Array.isArray(cur)) {
      if (!/^\d+$/.test(seg)) return cloned;
      const idx = Number(seg);
      if (!Number.isInteger(idx) || idx < 0 || idx > MAX_ARRAY_INDEX) return cloned;
      const existing = cur[idx];
      if (existing === undefined || existing === null) {
        cur[idx] = nextIsIdx ? [] : {};
      } else if (!isPlainObject(existing) && !Array.isArray(existing)) {
        // Do not silently clobber intermediate primitives (matches reference DataModel).
        return cloned;
      }
      cur = cur[idx] as Record<string, unknown> | unknown[];
    } else {
      const existing = Object.prototype.hasOwnProperty.call(cur, seg) ? cur[seg] : undefined;
      if (existing === undefined || existing === null) {
        cur[seg] = nextIsIdx ? [] : {};
      } else if (!isPlainObject(existing) && !Array.isArray(existing)) {
        return cloned;
      }
      cur = cur[seg] as Record<string, unknown> | unknown[];
    }
  }
  const leaf = segs[segs.length - 1];
  if (DANGEROUS_KEYS.has(leaf)) return cloned;
  if (Array.isArray(cur)) {
    if (!/^\d+$/.test(leaf)) return cloned;
    const idx = Number(leaf);
    if (!Number.isInteger(idx) || idx < 0 || idx > MAX_ARRAY_INDEX) return cloned;
    // Reference DataModel sets array slots to null rather than splicing & shifting indices.
    if (deleteOnNull && value === null) {
      if (idx < cur.length) cur[idx] = null;
    } else {
      cur[idx] = clonePlain(value);
    }
  } else if (deleteOnNull && value === null) {
    delete cur[leaf];
  } else {
    cur[leaf] = clonePlain(value);
  }
  return cloned;
}
