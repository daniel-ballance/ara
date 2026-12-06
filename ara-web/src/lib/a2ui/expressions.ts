import { isPlainObject, resolveJsonPointer } from './pointers';
import { type A2UIChecksResult, type A2UITemplateChildList } from '../protocol/surface';

export const MAX_REGEX_PATTERN_CODE_POINTS = 256;

export const MAX_REGEX_VALUE_CODE_POINTS = 10000;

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
