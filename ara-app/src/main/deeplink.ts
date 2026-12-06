import type { DeepLinkTarget } from '../shared/ipc';

const SAFE_SLUG_RE = /^[A-Za-z0-9_.-]{1,64}$/;

/**
 * Parse and strictly allowlist `ara://` deep links.
 *
 * Allowed forms (navigation-only; never auto-confirms or triggers mutations):
 *   - `ara://module/<moduleId>`
 *   - `ara://module/<moduleId>/record/<recordId>`
 *   - `ara://env/<envName>/module/<moduleId>`
 *   - `ara://env/<envName>/module/<moduleId>/record/<recordId>`
 */
export function parseAraDeepLink(rawUrl: string): DeepLinkTarget | null {
  if (typeof rawUrl !== 'string') return null;
  const trimmed = rawUrl.trim();
  if (!trimmed.toLowerCase().startsWith('ara://')) return null;

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (parsed.protocol !== 'ara:' || parsed.username || parsed.password) {
    return null;
  }

  const host = parsed.hostname.toLowerCase();
  const segments = parsed.pathname
    .split('/')
    .filter((seg) => seg.length > 0)
    .map((seg) => {
      try {
        return decodeURIComponent(seg);
      } catch {
        return '';
      }
    });

  if (segments.some((seg) => !seg || seg === '.' || seg === '..' || !SAFE_SLUG_RE.test(seg))) {
    return null;
  }

  if (host === 'module') {
    if (segments.length === 1) {
      return { env: null, moduleId: segments[0], recordId: null };
    }
    if (segments.length === 3 && segments[1] === 'record') {
      return { env: null, moduleId: segments[0], recordId: segments[2] };
    }
    return null;
  }

  if (host === 'env') {
    if (segments.length === 3 && segments[1] === 'module') {
      return { env: segments[0], moduleId: segments[2], recordId: null };
    }
    if (segments.length === 5 && segments[1] === 'module' && segments[3] === 'record') {
      return { env: segments[0], moduleId: segments[2], recordId: segments[4] };
    }
    return null;
  }

  return null;
}

export function extractDeepLinkFromArgv(argv: readonly string[]): DeepLinkTarget | null {
  for (const arg of argv) {
    if (typeof arg === 'string' && arg.toLowerCase().startsWith('ara://')) {
      const target = parseAraDeepLink(arg);
      if (target) return target;
    }
  }
  return null;
}
