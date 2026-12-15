import type { ApiMethod, AraRequestInput, AraRequestResult } from '../shared/ipc';
import type { CredentialVault } from './credentials';

const ALLOWED_METHODS = new Set<ApiMethod>(['GET', 'POST', 'PUT', 'PATCH', 'DELETE']);

const ALLOWED_PATH_PREFIXES = [
  /^\/health(?:\?.*)?$/,
  /^\/customizations(?:\?.*)?$/,
  /^\/ui\/capabilities(?:\/[A-Za-z0-9_.:%-]+)?(?:\?.*)?$/,
  /^\/events(?:\?.*)?$/,
  /^\/runtime\/autonomy(?:\?.*)?$/,
  /^\/runtime\/audit(?:\?.*)?$/,
  /^\/runtime\/apps(?:\?.*)?$/,
  /^\/runtime\/triage(?:\/[A-Za-z0-9_.:/%-]+)?(?:\?.*)?$/,
  /^\/streams\/logs(?:\/[A-Za-z0-9_.:%-]+)?(?:\?.*)?$/,
  /^\/agents(?:\?.*)?$/,
  /^\/models(?:\?.*)?$/,
  /^\/ag-ui(?:\?.*)?$/,
  /^\/commands(?:\?.*)?$/,
  /^\/a2ui\/action(?:\?.*)?$/,
  /^\/ask-user\/[^/?#]+(?:\?.*)?$/,
  /^\/modules\/[A-Za-z0-9_.:%-]+(?:\/(?:mount|surfaces|surface-action|presence))?(?:\?.*)?$/,
  /^\/scopes\/[A-Za-z0-9_.:%-]+\/views\/[A-Za-z0-9_.:%-]+\/page-state(?:\?.*)?$/,
  /^\/canvases\/templates(?:\/[A-Za-z0-9_.:%-]+)?(?:\?.*)?$/,
  /^\/sessions(?:\/[A-Za-z0-9_.:%-]+(?:\/resume)?)?(?:\?.*)?$/,
  /^\/threads(?:\/[A-Za-z0-9_.:%-]+(?:\/[A-Za-z0-9_.:/%-]+)?)?(?:\?.*)?$/,
  /^\/projects(?:\/[A-Za-z0-9_.:%-]+(?:\/wake)?)?(?:\?.*)?$/,
];

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]']);

export function isLoopbackServer(raw: string): boolean {
  return LOOPBACK_HOSTS.has(new URL(raw).hostname.toLowerCase());
}

export function validateServerUrl(raw: string): string {
  const trimmed = String(raw || '').trim();
  if (!trimmed) {
    throw new Error('Server URL is required.');
  }
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error(`Invalid server URL: ${trimmed}`);
  }
  if (parsed.username || parsed.password) {
    throw new Error('Server URL must not embed credentials.');
  }
  const protocol = parsed.protocol.toLowerCase();
  if (protocol === 'https:') {
    return parsed.origin;
  }
  if (protocol === 'http:' && LOOPBACK_HOSTS.has(parsed.hostname.toLowerCase())) {
    return parsed.origin;
  }
  throw new Error('Only https:// URLs or loopback http:// (127.0.0.1 / localhost) URLs are allowed.');
}

export function validateApiPath(raw: string): string {
  if (typeof raw !== 'string' || !raw.startsWith('/')) {
    throw new Error('API path must start with "/".');
  }
  const pathOnly = raw.split('?', 1)[0];
  if (
    raw.startsWith('//') ||
    raw.includes('\\') ||
    raw.includes('..') ||
    /[\r\n]/.test(raw) ||
    /%2e|%2f|%5c/i.test(pathOnly)
  ) {
    throw new Error('Disallowed characters or traversal in API path.');
  }
  if (!ALLOWED_PATH_PREFIXES.some((pattern) => pattern.test(raw))) {
    throw new Error(`Disallowed API path: ${raw}`);
  }
  return raw;
}

export function pinCoDriverView(body: unknown, windowId: string | undefined): void {
  if (!body || typeof body !== 'object') return;
  type Forwarded = { ara?: { coDriver?: { viewId?: string } } };
  const input = body as { forwardedProps?: Forwarded; forwarded_props?: Forwarded };
  for (const props of [input.forwardedProps, input.forwarded_props]) {
    const coDriver = props?.ara?.coDriver;
    if (coDriver && typeof coDriver === 'object') {
      if (!windowId) throw new Error('CoDriver requires a managed window.');
      coDriver.viewId = windowId;
    }
  }
}

export type FetchLike = (input: string | URL | Request, init?: RequestInit) => Promise<Response>;

export class AraMainTransport {
  private readonly vault: CredentialVault;
  private readonly fetchFn: FetchLike;

  constructor(vault: CredentialVault, fetchFn: FetchLike = fetch) {
    this.vault = vault;
    this.fetchFn = fetchFn;
  }

  private authHeaders(extra?: Record<string, string>): Record<string, string> {
    const headers: Record<string, string> = { ...extra };
    const token = this.vault.getToken();
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
    return headers;
  }

  async request<T = unknown>(input: AraRequestInput): Promise<AraRequestResult<T>> {
    const method: ApiMethod = input.method ?? 'GET';
    if (!ALLOWED_METHODS.has(method)) {
      return { ok: false, status: 400, data: null, error: `Unsupported method: ${String(method)}` };
    }
    let url: string;
    try {
      const base = validateServerUrl(this.vault.getServerUrl());
      const path = validateApiPath(input.path);
      url = `${base}${path}`;
    } catch (err) {
      return {
        ok: false,
        status: 400,
        data: null,
        error: err instanceof Error ? err.message : String(err),
      };
    }

    const headers = this.authHeaders({ Accept: 'application/json' });
    const init: RequestInit = { method, headers, redirect: 'error' };
    if (input.body !== undefined && method !== 'GET') {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(input.body);
    }

    try {
      const resp = await this.fetchFn(url, init);
      const text = await resp.text();
      let data: T | null = null;
      let parseFailed = false;
      if (text) {
        try {
          data = JSON.parse(text) as T;
        } catch {
          parseFailed = true;
        }
      }
      if (!resp.ok) {
        const detail =
          data && typeof data === 'object' && 'detail' in (data as Record<string, unknown>)
            ? String((data as Record<string, unknown>).detail)
            : text.trim() || `HTTP ${resp.status}`;
        return { ok: false, status: resp.status, data, error: detail };
      }
      if (parseFailed) {
        return { ok: false, status: resp.status, data: null, error: 'Non-JSON response' };
      }
      return { ok: true, status: resp.status, data };
    } catch (err) {
      return {
        ok: false,
        status: 0,
        data: null,
        error: err instanceof Error ? err.message : String(err),
      };
    }
  }

  openSseStream(options: {
    method: 'GET' | 'POST';
    path: string;
    body?: Record<string, unknown>;
    onOpen?: () => void;
    onEvent: (payload: unknown) => void;
    onError: (message: string, status?: number, code?: string) => void;
    onDone?: () => void;
  }): () => void {
    const controller = new AbortController();
    let url: string;
    try {
      const base = validateServerUrl(this.vault.getServerUrl());
      const path = validateApiPath(options.path);
      url = `${base}${path}`;
    } catch (err) {
      options.onError(err instanceof Error ? err.message : String(err));
      return () => {};
    }

    const headers = this.authHeaders({ Accept: 'text/event-stream' });
    const init: RequestInit = {
      method: options.method,
      headers,
      signal: controller.signal,
      redirect: 'error',
    };
    if (options.method === 'POST' && options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(options.body);
    }

    void (async () => {
      try {
        const resp = await this.fetchFn(url, init);
        if (!resp.ok || !resp.body) {
          const problem = await resp.json().catch(() => null) as { detail?: unknown; code?: unknown } | null;
          if (controller.signal.aborted) return;
          const detail = typeof problem?.detail === 'string' && problem.detail.trim()
            ? problem.detail : `Stream failed with HTTP ${resp.status}`;
          const code = options.method === 'POST' && resp.status === 409 && problem?.code === 'stale_page_rev'
            ? problem.code : undefined;
          options.onError(detail, resp.status, code);
          return;
        }
        options.onOpen?.();
        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const frames = buffer.split(/\r?\n\r?\n/);
          buffer = frames.pop() ?? '';
          for (const frame of frames) {
            const dataLines = frame
              .split(/\r?\n/)
              .filter((line) => line.startsWith('data:'))
              .map((line) => line.slice(5).trimStart());
            if (!dataLines.length) continue;
            const raw = dataLines.join('\n');
            if (!raw || raw === '[DONE]') continue;
            try {
              options.onEvent(JSON.parse(raw));
            } catch {
              options.onEvent({ raw });
            }
          }
        }
        options.onDone?.();
      } catch (err) {
        if (controller.signal.aborted) return;
        options.onError(err instanceof Error ? err.message : String(err));
      }
    })();

    return () => {
      controller.abort();
    };
  }
}
