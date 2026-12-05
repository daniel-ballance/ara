/**
 * Official Google A2UI v1.0 protocol processor, data-binding resolver, and
 * Basic Catalog v1.0 function evaluator for `ara-web`.
 *
 * Implements the A2UI v1.0 specification (https://a2ui.org/specification/v1.0-a2ui/):
 * - Agent -> Renderer messages: `createSurface`, `updateComponents`, `updateDataModel`, `deleteSurface`
 * - Renderer -> Agent action envelope: `{ version: "1.0", action: { name, surfaceId, sourceComponentId, timestamp, context, userMessage? } }`
 * - Dynamic bindings: `{ "@path": "..." }` (RFC 6901 JSON Pointer, absolute & relative)
 * - Function calls: `{ "@call": "<fn>", "args": { ... } }` (all 14 Basic Catalog v1.0 functions + `@index`)
 * - Bounded ReDoS-safe regex evaluation, `@checks` validation with `{valid}` coercion,
 *   prototype-pollution-safe `Object.create(null)` component maps, and `MAX_ARRAY_INDEX` caps.
 */

export const A2UI_PROTOCOL_VERSION = '1.0' as const;
export const A2UI_ACTIVITY_TYPE = 'a2ui-surface' as const;
export const A2UI_OPERATIONS_KEY = 'a2ui_operations' as const;
export const BASIC_CATALOG_ID =
  'https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json' as const;

export const MAX_SURFACE_NODES = 1024;
export const MAX_SURFACE_DEPTH = 32;
export const MAX_ARRAY_INDEX = 10000;
export const MAX_REGEX_PATTERN_CODE_POINTS = 256;
export const MAX_REGEX_VALUE_CODE_POINTS = 10000;

const DANGEROUS_KEYS = new Set(['__proto__', 'constructor', 'prototype']);

export interface A2UIAccessibility {
  label?: unknown;
  description?: unknown;
  live?: 'off' | 'polite' | 'assertive';
  hidden?: unknown;
}

export interface A2UIComponentDef {
  id: string;
  component: string;
  '@catalogId'?: string;
  '@accessibility'?: A2UIAccessibility;
  '@metadata'?: Record<string, unknown>;
  '@checks'?: A2UICheckRule[];
  weight?: number;
  [key: string]: unknown;
}

export interface A2UICreateSurfacePayload {
  surfaceId: string;
  catalogId?: string;
  sendDataModel?: boolean;
  components?: A2UIComponentDef[];
  dataModel?: Record<string, unknown>;
  metadata?: Record<string, unknown>;
}

export interface A2UIUpdateComponentsPayload {
  surfaceId: string;
  components: A2UIComponentDef[];
}

export interface A2UIUpdateDataModelPayload {
  surfaceId: string;
  path?: string;
  value: unknown;
}

export interface A2UIDeleteSurfacePayload {
  surfaceId: string;
}

export type A2UIMessage =
  | { version?: string; createSurface: A2UICreateSurfacePayload }
  | { version?: string; updateComponents: A2UIUpdateComponentsPayload }
  | { version?: string; updateDataModel: A2UIUpdateDataModelPayload }
  | { version?: string; deleteSurface: A2UIDeleteSurfacePayload };

export interface A2UIRendererAction {
  name: string;
  surfaceId: string;
  sourceComponentId: string;
  timestamp: string;
  context: Record<string, unknown>;
  userMessage?: string;
}

export interface A2UIActionMessage {
  version: '1.0';
  action: A2UIRendererAction;
}

export interface A2UISurfaceState {
  surfaceId: string;
  catalogId: string;
  sendDataModel: boolean;
  components: Record<string, A2UIComponentDef>;
  dataModel: Record<string, unknown>;
  initialDataModel?: Record<string, unknown>;
  deleted: boolean;
}

export interface A2UICheckRule {
  condition: unknown;
  message?: string;
}

export interface A2UIChecksResult {
  valid: boolean;
  errors: string[];
}

export interface A2UITemplateChildList {
  componentId: string;
  path: string;
}

function isPlainObject(val: unknown): val is Record<string, unknown> {
  return typeof val === 'object' && val !== null && !Array.isArray(val);
}

/**
 * Pure JSON-value deep clone that safely unwraps Svelte 5 `$state` proxies
 * without hitting `structuredClone` DataCloneError exceptions.
 */
function clonePlain<T>(val: T, seen = new WeakSet<object>()): T {
  if (val === null || typeof val !== 'object') return val;
  if (seen.has(val as object)) return null as T;
  seen.add(val as object);
  if (Array.isArray(val)) {
    return val.map((item) => clonePlain(item, seen)) as unknown as T;
  }
  const out: Record<string, unknown> = {};
  for (const key of Object.keys(val as Record<string, unknown>)) {
    if (DANGEROUS_KEYS.has(key)) continue;
    out[key] = clonePlain((val as Record<string, unknown>)[key], seen);
  }
  return out as T;
}

function createComponentMap(
  source?: Record<string, A2UIComponentDef>,
): Record<string, A2UIComponentDef> {
  const map = Object.create(null) as Record<string, A2UIComponentDef>;
  if (source) {
    for (const key of Object.keys(source)) {
      if (!DANGEROUS_KEYS.has(key)) {
        map[key] = source[key];
      }
    }
  }
  return map;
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

export function createEmptySurface(
  surfaceId: string,
  catalogId: string = BASIC_CATALOG_ID,
): A2UISurfaceState {
  return {
    surfaceId,
    catalogId,
    sendDataModel: false,
    components: createComponentMap(),
    dataModel: {},
    deleted: false,
  };
}

/**
 * Convert a Canvas/inline `SurfaceRecord` A2UI v1.0 payload into the normalized
 * `A2UISurfaceState` expected by `<A2UISurface>` and `<A2UINode>`.
 */
export function surfaceRecordToA2UIState(rec: {
  surfaceId: string;
  payload: {
    kind: string;
    catalogId?: string;
    sendDataModel?: boolean;
    components?: unknown[];
    dataModel?: Record<string, unknown>;
    initialDataModel?: Record<string, unknown>;
  };
}): A2UISurfaceState {
  const catalogId =
    typeof rec.payload.catalogId === 'string' && rec.payload.catalogId
      ? rec.payload.catalogId
      : BASIC_CATALOG_ID;
  const components = createComponentMap();
  if (Array.isArray(rec.payload.components)) {
    for (const comp of rec.payload.components) {
      if (
        isPlainObject(comp) &&
        typeof comp.id === 'string' &&
        comp.id &&
        !DANGEROUS_KEYS.has(comp.id) &&
        typeof comp.component === 'string'
      ) {
        components[comp.id] = clonePlain(comp) as A2UIComponentDef;
      }
    }
  }
  const dataModel = isPlainObject(rec.payload.dataModel) ? clonePlain(rec.payload.dataModel) : {};
  const initialDataModel = isPlainObject(rec.payload.initialDataModel)
    ? clonePlain(rec.payload.initialDataModel)
    : clonePlain(dataModel);
  return {
    surfaceId: rec.surfaceId,
    catalogId,
    sendDataModel: Boolean(rec.payload.sendDataModel),
    components,
    dataModel,
    initialDataModel,
    deleted: false,
  };
}

export function applyA2UIOperations(
  prev: A2UISurfaceState | null,
  surfaceId: string,
  ops: readonly unknown[],
): A2UISurfaceState {
  let state: A2UISurfaceState = prev
    ? {
        surfaceId: prev.surfaceId,
        catalogId: prev.catalogId,
        sendDataModel: prev.sendDataModel,
        components: createComponentMap(prev.components),
        dataModel: clonePlain(prev.dataModel),
        ...(prev.initialDataModel ? { initialDataModel: clonePlain(prev.initialDataModel) } : {}),
        deleted: prev.deleted,
      }
    : createEmptySurface(surfaceId);

  for (const rawOp of ops) {
    if (!isPlainObject(rawOp)) continue;

    if (isPlainObject(rawOp.createSurface)) {
      const cs = rawOp.createSurface as unknown as A2UICreateSurfacePayload;
      if (typeof cs.surfaceId === 'string' && cs.surfaceId && cs.surfaceId !== surfaceId) {
        continue;
      }
      const cid = typeof cs.catalogId === 'string' && cs.catalogId ? cs.catalogId : BASIC_CATALOG_ID;
      // Per A2UI v1.0 spec, apply dataModel first, then components.
      const nextData = isPlainObject(cs.dataModel) ? clonePlain(cs.dataModel) : {};
      const nextComponents = createComponentMap();
      if (Array.isArray(cs.components)) {
        for (const comp of cs.components) {
          if (
            isPlainObject(comp) &&
            typeof comp.id === 'string' &&
            comp.id &&
            !DANGEROUS_KEYS.has(comp.id) &&
            typeof comp.component === 'string'
          ) {
            nextComponents[comp.id] = clonePlain(comp) as A2UIComponentDef;
          }
        }
      }
      state = {
        surfaceId,
        catalogId: cid,
        sendDataModel: Boolean(cs.sendDataModel),
        components: nextComponents,
        dataModel: nextData,
        initialDataModel: clonePlain(nextData),
        deleted: false,
      };
      continue;
    }

    if (isPlainObject(rawOp.updateComponents)) {
      if (state.deleted) continue;
      const uc = rawOp.updateComponents as unknown as A2UIUpdateComponentsPayload;
      if (typeof uc.surfaceId === 'string' && uc.surfaceId && uc.surfaceId !== surfaceId) {
        continue;
      }
      if (Array.isArray(uc.components)) {
        for (const comp of uc.components) {
          if (
            isPlainObject(comp) &&
            typeof comp.id === 'string' &&
            comp.id &&
            !DANGEROUS_KEYS.has(comp.id) &&
            typeof comp.component === 'string'
          ) {
            state.components[comp.id] = clonePlain(comp) as A2UIComponentDef;
          }
        }
      }
      continue;
    }

    if (isPlainObject(rawOp.updateDataModel)) {
      if (state.deleted) continue;
      const ud = rawOp.updateDataModel as unknown as A2UIUpdateDataModelPayload;
      if (typeof ud.surfaceId === 'string' && ud.surfaceId && ud.surfaceId !== surfaceId) {
        continue;
      }
      const path = typeof ud.path === 'string' ? ud.path : '/';
      state.dataModel = setJsonPointer(state.dataModel, path, ud.value, '', true);
      continue;
    }

    if (isPlainObject(rawOp.deleteSurface)) {
      const ds = rawOp.deleteSurface as unknown as A2UIDeleteSurfacePayload;
      if (typeof ds.surfaceId === 'string' && ds.surfaceId && ds.surfaceId !== surfaceId) {
        continue;
      }
      state.deleted = true;
      state.components = createComponentMap();
      state.dataModel = {};
      continue;
    }
  }

  return state;
}

export function safeHref(raw: unknown): string | null {
  if (typeof raw !== 'string') return null;
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith('/')) return trimmed;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol === 'https:' || parsed.protocol === 'http:' || parsed.protocol === 'mailto:') {
      return parsed.toString();
    }
  } catch {
    return null;
  }
  return null;
}

export function isDataBinding(val: unknown): val is { '@path': string } {
  return isPlainObject(val) && typeof val['@path'] === 'string' && Object.keys(val).length === 1;
}

export function isFunctionCall(
  val: unknown,
): val is { '@call': string; args?: Record<string, unknown>; returnType?: string } {
  return isPlainObject(val) && typeof val['@call'] === 'string';
}

export function isTemplateChildList(val: unknown): val is A2UITemplateChildList {
  return (
    isPlainObject(val) &&
    typeof val.componentId === 'string' &&
    typeof val.path === 'string'
  );
}

/**
 * Check a regex pattern against the A2UI v1.0 Basic Catalog safety contract:
 * - Bounded length (<= 256 code points)
 * - No backreferences (`\1`-`\9`) or lookarounds (`(?=`, `(?!`, `(?<=`, `(?<!`)
 * - No nested quantifiers (a quantified group containing an inner quantifier)
 */
export function isSafeCatalogRegex(pattern: string): boolean {
  if ([...pattern].length > MAX_REGEX_PATTERN_CODE_POINTS) return false;
  let inClass = false;
  const groupHasQuantifier: boolean[] = [];

  for (let i = 0; i < pattern.length; i++) {
    const ch = pattern[i];
    if (ch === '\\') {
      const next = pattern[i + 1];
      if (!next) return false;
      // Reject backreferences
      if (!inClass && next >= '1' && next <= '9') return false;
      i++;
      continue;
    }
    if (inClass) {
      if (ch === ']') inClass = false;
      continue;
    }
    if (ch === '[') {
      inClass = true;
      continue;
    }
    if (ch === '(') {
      if (pattern[i + 1] === '?') {
        const after = pattern[i + 2];
        // Allow non-capturing `(?:...)` only; reject lookarounds & named backrefs.
        if (after !== ':') return false;
      }
      groupHasQuantifier.push(false);
      continue;
    }
    if (ch === ')') {
      const hadInnerQuant = groupHasQuantifier.pop() ?? false;
      const next = pattern[i + 1];
      const groupQuantified = next === '*' || next === '+' || next === '{';
      if (hadInnerQuant && groupQuantified) return false;
      if ((hadInnerQuant || groupQuantified) && groupHasQuantifier.length > 0) {
        groupHasQuantifier[groupHasQuantifier.length - 1] = true;
      }
      continue;
    }
    if (ch === '*' || ch === '+' || ch === '{') {
      if (ch === '{') {
        const close = pattern.indexOf('}', i + 1);
        if (close === -1) return false;
        const body = pattern.slice(i + 1, close);
        const parts = body.split(',');
        for (const p of parts) {
          if (p.trim() && Number(p.trim()) > 100) return false;
        }
      }
      if (groupHasQuantifier.length > 0) {
        groupHasQuantifier[groupHasQuantifier.length - 1] = true;
      }
    }
  }
  return !inClass && groupHasQuantifier.length === 0;
}

function formatDatePattern(date: Date, pattern: string): string {
  const pad = (n: number, len = 2) => String(n).padStart(len, '0');
  const monthsShort = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const monthsLong = [
    'January', 'February', 'March', 'April', 'May', 'June',
    'July', 'August', 'September', 'October', 'November', 'December',
  ];
  const hours24 = date.getHours();
  const hours12 = hours24 % 12 || 12;
  const tokens: Record<string, string> = {
    yyyy: pad(date.getFullYear(), 4),
    yy: pad(date.getFullYear() % 100, 2),
    MMMM: monthsLong[date.getMonth()],
    MMM: monthsShort[date.getMonth()],
    MM: pad(date.getMonth() + 1, 2),
    M: String(date.getMonth() + 1),
    dd: pad(date.getDate(), 2),
    d: String(date.getDate()),
    HH: pad(hours24, 2),
    H: String(hours24),
    hh: pad(hours12, 2),
    h: String(hours12),
    mm: pad(date.getMinutes(), 2),
    m: String(date.getMinutes()),
    ss: pad(date.getSeconds(), 2),
    s: String(date.getSeconds()),
    a: hours24 < 12 ? 'AM' : 'PM',
  };
  return pattern.replace(/yyyy|yy|MMMM|MMM|MM|M|dd|d|HH|H|hh|h|mm|m|ss|s|a/g, (m) => tokens[m] ?? m);
}

/**
 * Evaluate a single `${...}` interpolation expression inside `formatString`.
 * Supports JSON pointers (`/user/name`, `title`) and simple nested function calls
 * such as `formatNumber(value: /price, decimals: 2)` or `pluralize(value: /n, one: 'item', other: 'items')`.
 */
function evalFormatExpression(
  expr: string,
  dataModel: Record<string, unknown>,
  basePath: string,
  index?: number,
): unknown {
  const trimmed = expr.trim();
  if (!trimmed) return '';
  const fnMatch = trimmed.match(/^(@?[a-zA-Z_][\w]*)\s*\(([\s\S]*)\)$/);
  if (fnMatch) {
    const fnName = fnMatch[1];
    const argStr = fnMatch[2].trim();
    const args: Record<string, unknown> = {};
    if (argStr) {
      // Split top-level comma-separated `key: value` pairs.
      const pairs: string[] = [];
      let depth = 0;
      let quote: string | null = null;
      let start = 0;
      for (let i = 0; i < argStr.length; i++) {
        const c = argStr[i];
        if (quote) {
          if (c === '\\') {
            i++;
          } else if (c === quote) {
            quote = null;
          }
          continue;
        }
        if (c === "'" || c === '"') {
          quote = c;
        } else if (c === '(' || c === '[' || c === '{') {
          depth++;
        } else if (c === ')' || c === ']' || c === '}') {
          depth = Math.max(0, depth - 1);
        } else if (c === ',' && depth === 0) {
          pairs.push(argStr.slice(start, i));
          start = i + 1;
        }
      }
      pairs.push(argStr.slice(start));

      for (const pair of pairs) {
        const colon = pair.indexOf(':');
        if (colon === -1) continue;
        const k = pair.slice(0, colon).trim();
        const rawV = pair.slice(colon + 1).trim();
        if ((rawV.startsWith("'") && rawV.endsWith("'")) || (rawV.startsWith('"') && rawV.endsWith('"'))) {
          args[k] = rawV.slice(1, -1).replace(/\\(.)/g, '$1');
        } else if (rawV === 'true') {
          args[k] = true;
        } else if (rawV === 'false') {
          args[k] = false;
        } else if (/^-?\d+(?:\.\d+)?$/.test(rawV)) {
          args[k] = Number(rawV);
        } else {
          args[k] = evalFormatExpression(rawV, dataModel, basePath, index);
        }
      }
    }
    return evalBasicFunction(fnName, args, dataModel, basePath, index);
  }
  return resolveJsonPointer(dataModel, trimmed, basePath);
}

function evalFormatString(
  tmpl: string,
  dataModel: Record<string, unknown>,
  basePath: string,
  index?: number,
): string {
  let out = '';
  for (let i = 0; i < tmpl.length; i++) {
    if (tmpl[i] === '\\' && tmpl[i + 1] === '$' && tmpl[i + 2] === '{') {
      out += '${';
      i += 2;
      continue;
    }
    if (tmpl[i] === '$' && tmpl[i + 1] === '{') {
      let depth = 1;
      let j = i + 2;
      let quote: string | null = null;
      while (j < tmpl.length && depth > 0) {
        const c = tmpl[j];
        if (quote) {
          if (c === '\\') {
            j += 2;
            continue;
          }
          if (c === quote) quote = null;
        } else if (c === "'" || c === '"') {
          quote = c;
        } else if (c === '{') {
          depth++;
        } else if (c === '}') {
          depth--;
        }
        j++;
      }
      if (depth === 0) {
        const inner = tmpl.slice(i + 2, j - 1);
        const resolved = evalFormatExpression(inner, dataModel, basePath, index);
        out += resolved === undefined || resolved === null ? '' : String(resolved);
        i = j - 1;
        continue;
      }
    }
    out += tmpl[i];
  }
  return out;
}

export function coerceCheckBoolean(val: unknown): boolean {
  if (isPlainObject(val) && typeof val.valid === 'boolean') {
    return val.valid;
  }
  return Boolean(val);
}

function evalBasicFunction(
  name: string,
  args: Record<string, unknown>,
  dataModel: Record<string, unknown>,
  basePath: string,
  index?: number,
): unknown {
  const resolve = (v: unknown) => resolveDynamicValue(v, dataModel, basePath, index);

  if (name === '@index') {
    if (index === undefined) return undefined;
    const offsetRaw = args.offset !== undefined ? Number(resolve(args.offset)) : 0;
    const offset = Number.isFinite(offsetRaw) ? offsetRaw : 0;
    return index + offset;
  }

  if (name === 'required') {
    const v = resolve(args.value);
    if (v === null || v === undefined || v === false) return false;
    if (typeof v === 'string') return v.trim().length > 0;
    if (Array.isArray(v)) return v.length > 0;
    return true;
  }

  if (name === 'regex') {
    const v = String(resolve(args.value) ?? '');
    const pattern = String(resolve(args.pattern) ?? '');
    if ([...v].length > MAX_REGEX_VALUE_CODE_POINTS) return false;
    if (!isSafeCatalogRegex(pattern)) return false;
    try {
      return new RegExp(pattern, 'u').test(v);
    } catch {
      return false;
    }
  }

  if (name === 'length') {
    const v = resolve(args.value);
    const len = typeof v === 'string' || Array.isArray(v) ? v.length : 0;
    const min = args.min !== undefined ? Number(resolve(args.min)) : undefined;
    const max = args.max !== undefined ? Number(resolve(args.max)) : undefined;
    if (min !== undefined && !Number.isNaN(min) && len < min) return false;
    if (max !== undefined && !Number.isNaN(max) && len > max) return false;
    return true;
  }

  if (name === 'numeric') {
    const raw = resolve(args.value);
    if (raw === '' || raw === null || raw === undefined || typeof raw === 'boolean') return false;
    const v = Number(raw);
    if (Number.isNaN(v)) return false;
    const min = args.min !== undefined ? Number(resolve(args.min)) : undefined;
    const max = args.max !== undefined ? Number(resolve(args.max)) : undefined;
    if (min !== undefined && !Number.isNaN(min) && v < min) return false;
    if (max !== undefined && !Number.isNaN(max) && v > max) return false;
    return true;
  }

  if (name === 'email') {
    const v = String(resolve(args.value) ?? '').trim();
    return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(v);
  }

  if (name === 'formatString') {
    const tmpl = String(resolve(args.value) ?? '');
    return evalFormatString(tmpl, dataModel, basePath, index);
  }

  if (name === 'formatNumber') {
    const num = Number(resolve(args.value));
    if (Number.isNaN(num)) return '';
    const decimals = args.decimals !== undefined ? Number(resolve(args.decimals)) : undefined;
    const grouping = args.grouping !== undefined ? Boolean(resolve(args.grouping)) : true;
    return new Intl.NumberFormat(undefined, {
      useGrouping: grouping,
      ...(decimals !== undefined && !Number.isNaN(decimals)
        ? { minimumFractionDigits: decimals, maximumFractionDigits: decimals }
        : {}),
    }).format(num);
  }

  if (name === 'formatCurrency') {
    const num = Number(resolve(args.value));
    if (Number.isNaN(num)) return '';
    const currency = String(resolve(args.currency) ?? 'USD');
    const decimals = args.decimals !== undefined ? Number(resolve(args.decimals)) : undefined;
    const grouping = args.grouping !== undefined ? Boolean(resolve(args.grouping)) : true;
    try {
      return new Intl.NumberFormat(undefined, {
        style: 'currency',
        currency,
        useGrouping: grouping,
        ...(decimals !== undefined && !Number.isNaN(decimals)
          ? { minimumFractionDigits: decimals, maximumFractionDigits: decimals }
          : {}),
      }).format(num);
    } catch {
      return `${currency} ${num}`;
    }
  }

  if (name === 'formatDate') {
    const raw = resolve(args.value);
    const d = raw instanceof Date ? raw : new Date(String(raw ?? ''));
    if (Number.isNaN(d.getTime())) return String(raw ?? '');
    const fmt = args.format !== undefined ? String(resolve(args.format) ?? '').trim() : '';
    if (!fmt) return d.toLocaleString();
    return formatDatePattern(d, fmt);
  }

  if (name === 'pluralize') {
    const count = Number(resolve(args.value));
    if (count === 0 && args.zero !== undefined) return String(resolve(args.zero) ?? '');
    const category = new Intl.PluralRules().select(Number.isFinite(count) ? count : 0);
    if (category in args && args[category] !== undefined) {
      return String(resolve(args[category]) ?? '');
    }
    return String(resolve(args.other) ?? '');
  }

  if (name === 'and') {
    const values = Array.isArray(args.values) ? args.values : [];
    return values.every((item) => coerceCheckBoolean(resolve(item)));
  }

  if (name === 'or') {
    const values = Array.isArray(args.values) ? args.values : [];
    return values.some((item) => coerceCheckBoolean(resolve(item)));
  }

  if (name === 'not') {
    return !coerceCheckBoolean(resolve(args.value));
  }

  if (name === 'eq') {
    return deepEqualValues(resolve(args.a), resolve(args.b));
  }

  if (name === 'neq') {
    return !deepEqualValues(resolve(args.a), resolve(args.b));
  }

  return undefined;
}

function deepEqualValues(a: unknown, b: unknown): boolean {
  if (Object.is(a, b)) return true;
  if (Array.isArray(a) && Array.isArray(b)) {
    return a.length === b.length && a.every((item, i) => deepEqualValues(item, b[i]));
  }
  if (isPlainObject(a) && isPlainObject(b)) {
    const keysA = Object.keys(a);
    const keysB = Object.keys(b);
    return (
      keysA.length === keysB.length &&
      keysA.every((k) => Object.hasOwn(b, k) && deepEqualValues(a[k], b[k]))
    );
  }
  return false;
}

export function resolveDynamicValue(
  val: unknown,
  dataModel: Record<string, unknown>,
  basePath = '',
  index?: number,
): unknown {
  if (isDataBinding(val)) {
    return resolveJsonPointer(dataModel, val['@path'], basePath);
  }
  if (isFunctionCall(val)) {
    return evalBasicFunction(
      val['@call'],
      isPlainObject(val.args) ? val.args : {},
      dataModel,
      basePath,
      index,
    );
  }
  return val;
}

export function resolveDynamicString(
  val: unknown,
  dataModel: Record<string, unknown>,
  basePath = '',
  index?: number,
): string {
  const resolved = resolveDynamicValue(val, dataModel, basePath, index);
  if (resolved === null || resolved === undefined) return '';
  return String(resolved);
}

export function evaluateChecks(
  checks: unknown,
  dataModel: Record<string, unknown>,
  basePath = '',
  index?: number,
): A2UIChecksResult {
  if (!Array.isArray(checks)) return { valid: true, errors: [] };
  let valid = true;
  const errors: string[] = [];
  for (const rule of checks) {
    if (!isPlainObject(rule)) continue;
    const passed = coerceCheckBoolean(resolveDynamicValue(rule.condition, dataModel, basePath, index));
    if (!passed) {
      valid = false;
      if (typeof rule.message === 'string' && rule.message.trim()) {
        errors.push(rule.message);
      }
    }
  }
  return { valid, errors };
}

export type ResolvedButtonAction =
  | { kind: 'event'; message: A2UIActionMessage }
  | { kind: 'openUrl'; url: string }
  | { kind: 'dataModel'; nextDataModel: Record<string, unknown>; openUrl?: string }
  | null;

const CLIENT_DATA_ACTION_NAMES = new Set([
  'setData',
  'mergeData',
  'toggleData',
  'resetData',
  'batch',
]);

function applySingleClientCall(
  fnCall: Record<string, unknown>,
  curModel: Record<string, unknown>,
  initialDataModel: Record<string, unknown> | undefined,
  basePath: string,
  index?: number,
): { nextModel: Record<string, unknown>; changed: boolean; openUrl?: string } {
  const name = typeof fnCall['@call'] === 'string' ? fnCall['@call'] : '';
  const args = isPlainObject(fnCall.args) ? fnCall.args : {};

  if (name === 'openUrl') {
    const url = safeHref(resolveDynamicValue(args.url, curModel, basePath, index));
    return { nextModel: curModel, changed: false, ...(url ? { openUrl: url } : {}) };
  }

  if (name === 'setData' && typeof args.path === 'string' && args.path) {
    const resolvedVal = resolveDynamicValue(args.value, curModel, basePath, index);
    return {
      nextModel: setJsonPointer(curModel, args.path, resolvedVal, basePath),
      changed: true,
    };
  }

  if (name === 'toggleData' && typeof args.path === 'string' && args.path) {
    const current = resolveJsonPointer(curModel, args.path, basePath);
    return {
      nextModel: setJsonPointer(curModel, args.path, !Boolean(current), basePath),
      changed: true,
    };
  }

  if (name === 'mergeData' && isPlainObject(args.values)) {
    const resolvedEntries: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(args.values)) {
      if (DANGEROUS_KEYS.has(k)) continue;
      resolvedEntries[k] = resolveDynamicValue(v, curModel, basePath, index);
    }
    const targetPath = typeof args.path === 'string' && args.path.trim() ? args.path.trim() : '/';
    if (targetPath === '/') {
      return {
        nextModel: { ...clonePlain(curModel), ...clonePlain(resolvedEntries) },
        changed: true,
      };
    }
    const existing = resolveJsonPointer(curModel, targetPath, basePath);
    const merged = isPlainObject(existing)
      ? { ...clonePlain(existing), ...clonePlain(resolvedEntries) }
      : clonePlain(resolvedEntries);
    return {
      nextModel: setJsonPointer(curModel, targetPath, merged, basePath),
      changed: true,
    };
  }

  if (name === 'resetData') {
    const source = isPlainObject(args.values)
      ? clonePlain(args.values)
      : clonePlain(initialDataModel ?? {});
    if (Array.isArray(args.paths) && args.paths.length > 0) {
      let next = clonePlain(curModel);
      for (const rawPath of args.paths.slice(0, 64)) {
        if (typeof rawPath !== 'string' || !rawPath) continue;
        const resetVal = resolveJsonPointer(source, rawPath, basePath);
        next = setJsonPointer(next, rawPath, resetVal, basePath);
      }
      return { nextModel: next, changed: true };
    }
    return { nextModel: source, changed: true };
  }

  return { nextModel: curModel, changed: false };
}

export function resolveButtonAction(
  surfaceId: string,
  componentId: string,
  actionDef: unknown,
  dataModel: Record<string, unknown>,
  basePath = '',
  index?: number,
  initialDataModel?: Record<string, unknown>,
): ResolvedButtonAction {
  if (!isPlainObject(actionDef)) return null;

  if (isPlainObject(actionDef.event) && typeof actionDef.event.name === 'string') {
    const ev = actionDef.event;
    const actionName = String(ev.name);
    const resolvedContext: Record<string, unknown> = {};
    if (isPlainObject(ev.context)) {
      for (const [k, v] of Object.entries(ev.context)) {
        resolvedContext[k] = resolveDynamicValue(v, dataModel, basePath, index);
      }
    }
    const userMessage =
      ev.userMessage !== undefined
        ? resolveDynamicString(ev.userMessage, dataModel, basePath, index) || undefined
        : undefined;
    return {
      kind: 'event',
      message: {
        version: '1.0',
        action: {
          name: actionName,
          surfaceId,
          sourceComponentId: componentId,
          timestamp: new Date().toISOString(),
          context: resolvedContext,
          ...(userMessage ? { userMessage } : {}),
        },
      },
    };
  }

  if (isPlainObject(actionDef.functionCall) && typeof actionDef.functionCall['@call'] === 'string') {
    const callName = actionDef.functionCall['@call'];
    if (callName === 'openUrl') {
      const args = isPlainObject(actionDef.functionCall.args) ? actionDef.functionCall.args : {};
      const url = safeHref(resolveDynamicValue(args.url, dataModel, basePath, index));
      if (url) return { kind: 'openUrl', url };
      return null;
    }
    if (callName === 'batch') {
      const args = isPlainObject(actionDef.functionCall.args) ? actionDef.functionCall.args : {};
      const calls = Array.isArray(args.calls) ? args.calls.slice(0, 16) : [];
      let cur = clonePlain(dataModel);
      let anyChanged = false;
      let openUrl: string | undefined;
      for (const rawCall of calls) {
        if (!isPlainObject(rawCall) || rawCall['@call'] === 'batch') continue;
        const step = applySingleClientCall(rawCall, cur, initialDataModel, basePath, index);
        cur = step.nextModel;
        anyChanged ||= step.changed;
        if (step.openUrl) openUrl = step.openUrl;
      }
      if (anyChanged) {
        return { kind: 'dataModel', nextDataModel: cur, ...(openUrl ? { openUrl } : {}) };
      }
      if (openUrl) return { kind: 'openUrl', url: openUrl };
      return null;
    }
    if (CLIENT_DATA_ACTION_NAMES.has(callName)) {
      const step = applySingleClientCall(
        actionDef.functionCall,
        dataModel,
        initialDataModel,
        basePath,
        index,
      );
      if (step.changed) return { kind: 'dataModel', nextDataModel: step.nextModel };
    }
  }

  return null;
}

interface ChildEntry {
  id: string;
  childBasePath: string;
  childIndex?: number;
  key: string;
}

export function resolveA2UIChildren(
  rawChildren: unknown,
  dataModel: A2UISurfaceState['dataModel'],
  basePath: string,
  itemIndex?: number,
  limit = MAX_SURFACE_NODES + 1,
): ChildEntry[] {
  if (Array.isArray(rawChildren)) {
    return rawChildren.slice(0, limit)
      .filter((id): id is string => typeof id === 'string' && id.length > 0)
      .map((id, idx) => ({ id, childBasePath: basePath, childIndex: itemIndex, key: `${id}-${idx}` }));
  }
  if (isTemplateChildList(rawChildren)) {
    const targetPath = normalizePointer(rawChildren.path, basePath);
    const collection = resolveJsonPointer(dataModel, targetPath);
    if (Array.isArray(collection)) {
      return collection.slice(0, limit).map((_item, idx) => ({
        id: rawChildren.componentId,
        childBasePath: `${targetPath === '/' ? '' : targetPath}/${idx}`,
        childIndex: idx,
        key: `${rawChildren.componentId}-${idx}`,
      }));
    }
    if (collection && typeof collection === 'object') {
      return Object.keys(collection).slice(0, limit).map((k, idx) => ({
        id: rawChildren.componentId,
        childBasePath: `${targetPath === '/' ? '' : targetPath}/${k.replace(/~/g, "~0").replace(/\//g, "~1")}`,
        childIndex: idx,
        key: `${rawChildren.componentId}-${k}`,
      }));
    }
  }
  return [];
}


/** Bound the expanded graph before mounting it, including inactive tabs and modal content. */
export function isSurfaceWithinBudget(surface: A2UISurfaceState): boolean {
  const pending = [{ id: 'root', path: '', ancestors: [] as string[] }];
  let count = 0;
  while (pending.length) {
    const { id, path, ancestors } = pending.pop()!;
    const node = Object.hasOwn(surface.components, id) ? surface.components[id] : undefined;
    if (!node || ancestors.includes(id)) continue;
    if (++count > MAX_SURFACE_NODES || ancestors.length > MAX_SURFACE_DEPTH) return false;
    const children = resolveA2UIChildren(node.children, surface.dataModel, path,
      undefined, MAX_SURFACE_NODES - count + 1);
    for (const child of [node.child, node.trigger, node.content, node.fallback]) {
      if (typeof child === 'string') children.push({ id: child, childBasePath: path, key: child });
    }
    if (Array.isArray(node.tabs)) {
      for (const tab of node.tabs.slice(0, MAX_SURFACE_NODES + 1)) {
        if (isPlainObject(tab) && typeof tab.child === 'string') {
          children.push({ id: tab.child, childBasePath: path, key: tab.child });
        }
      }
    }
    const lineage = [...ancestors, id];
    for (const child of children) {
      pending.push({ id: child.id, path: child.childBasePath, ancestors: lineage });
    }
  }
  return true;
}
