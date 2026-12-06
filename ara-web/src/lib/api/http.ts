export interface AGUIRequestOptions {
  baseUrl?: string;
  token?: string | null;
}

export class HttpStatusError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

export class UnauthorizedError extends Error {
  constructor(message = 'Authentication required') {
    super(message);
    this.name = 'UnauthorizedError';
  }
}

export class ThreadRunRequestError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

function buildUrl(baseUrl: string, path: string): string {
  const cleanBase = baseUrl.replace(/\/+$/, '');
  const cleanPath = path.startsWith('/') ? path : `/${path}`;
  return cleanBase ? `${cleanBase}${cleanPath}` : cleanPath;
}

function buildHeaders(
  token: string | null | undefined,
  extra: Record<string, string> = {},
): Record<string, string> {
  const headers: Record<string, string> = { ...extra };
  const trimmed = token?.trim();
  if (trimmed) {
    headers['Authorization'] = `Bearer ${trimmed}`;
  }
  return headers;
}

export async function readErrorDetail(resp: Response): Promise<string> {
  try {
    const text = await resp.text();
    if (!text.trim()) return `HTTP ${resp.status}`;
    try {
      const parsed = JSON.parse(text) as { detail?: unknown };
      if (typeof parsed.detail === 'string') return parsed.detail;
      return text.slice(0, 240);
    } catch {
      return text.slice(0, 240);
    }
  } catch {
    return `HTTP ${resp.status}`;
  }
}

export function request(
  opts: AGUIRequestOptions,
  path: string,
  { headers, ...init }: Omit<RequestInit, 'headers'> & { headers?: Record<string, string> } = {},
): Promise<Response> {
  return fetch(buildUrl(opts.baseUrl ?? '', path), { ...init, headers: buildHeaders(opts.token, headers) });
}

export function requireAuthorization(response: Response): void {
  if (response.status === 401 || response.status === 403) throw new UnauthorizedError();
}

export async function requireSuccess(response: Response, includeStatus = false): Promise<void> {
  if (response.ok) return;
  const detail = await readErrorDetail(response);
  throw includeStatus ? new HttpStatusError(response.status, detail) : new Error(detail);
}
