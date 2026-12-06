import { describe, expect, it } from 'vitest';
import { CredentialVault } from '../src/main/credentials';
import {
  AraMainTransport,
  pinCoDriverView,
  validateApiPath,
  validateServerUrl,
  type FetchLike,
} from '../src/main/transport';

describe('AraMainTransport security & proxy boundaries', () => {
  it('validates loopback http and https server URLs and rejects unsafe schemes', () => {
    expect(validateServerUrl('http://127.0.0.1:8000')).toBe('http://127.0.0.1:8000');
    expect(validateServerUrl('http://localhost:18099/ignored')).toBe('http://localhost:18099');
    expect(validateServerUrl('https://ara.ops.example')).toBe('https://ara.ops.example');

    expect(() => validateServerUrl('http://example.com:8000')).toThrow();
    expect(() => validateServerUrl('file:///etc/passwd')).toThrow();
    expect(() => validateServerUrl('https://user:pass@ara.ops.example')).toThrow();
  });

  it('enforces relative API path allowlist against SSRF and traversal', () => {
    expect(validateApiPath('/health')).toBe('/health');
    expect(validateApiPath('/modules/fleet-ops/mount')).toBe('/modules/fleet-ops/mount');
    expect(validateApiPath('/scopes/mod:fleet-ops/views/win-1/page-state')).toBe(
      '/scopes/mod:fleet-ops/views/win-1/page-state',
    );
    expect(validateApiPath('/scopes/mod%3Afleet-ops/views/win-1/page-state')).toBe(
      '/scopes/mod%3Afleet-ops/views/win-1/page-state',
    );
    expect(validateApiPath('/runtime/autonomy')).toBe('/runtime/autonomy');
    expect(validateApiPath('/events?thread_id=mod%3Afleet-ops')).toBe(
      '/events?thread_id=mod%3Afleet-ops',
    );

    expect(() => validateApiPath('https://evil.example/steal')).toThrow();
    expect(() => validateApiPath('//evil.example/steal')).toThrow();
    expect(() => validateApiPath('/modules/../../etc/passwd')).toThrow();
    expect(() => validateApiPath('/modules/%2e%2e/secret')).toThrow();
    expect(() => validateApiPath('/scopes/mod%2Fevil/views/win-1/page-state')).toThrow();
    expect(() => validateApiPath('/_internal/drain')).toThrow();
  });

  it('injects Authorization Bearer token strictly inside main process requests', async () => {
    const seen: Array<{ url: string; headers: Record<string, string>; body?: string }> = [];
    const mockFetch: FetchLike = async (input, init) => {
      seen.push({
        url: String(input),
        headers: (init?.headers ?? {}) as Record<string, string>,
        body: typeof init?.body === 'string' ? init.body : undefined,
      });
      return new Response(JSON.stringify({ ok: true, mode: 'observe' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    };

    const vault = new CredentialVault({ defaultServerUrl: 'http://127.0.0.1:18099' });
    vault.applySessionOverride({ token: 'main-only-token' });
    const transport = new AraMainTransport(vault, mockFetch);

    const res = await transport.request<{ ok: boolean; mode: string }>({
      method: 'PUT',
      path: '/runtime/autonomy',
      body: { mode: 'observe' },
    });

    expect(res.ok).toBe(true);
    expect(res.data).toEqual({ ok: true, mode: 'observe' });
    expect(seen).toHaveLength(1);
    expect(seen[0].url).toBe('http://127.0.0.1:18099/runtime/autonomy');
    expect(seen[0].headers.Authorization).toBe('Bearer main-only-token');
    expect(seen[0].body).toBe('{"mode":"observe"}');
  });

  it('rejects disallowed paths without invoking fetch', async () => {
    let called = false;
    const mockFetch: FetchLike = async () => {
      called = true;
      return new Response('nope', { status: 200 });
    };
    const vault = new CredentialVault({ defaultServerUrl: 'http://127.0.0.1:18099' });
    const transport = new AraMainTransport(vault, mockFetch);

    const res = await transport.request({ path: '/_internal/drain', method: 'POST' });
    expect(res.ok).toBe(false);
    expect(res.status).toBe(400);
    expect(called).toBe(false);
  });
});

it('pins CoDriver identity for both AG-UI wire field spellings', () => {
  const coDriver = { moduleId: 'fleet', pageRev: 6, viewId: 'spoofed-window' };
  const forwardedProps = { ara: { coDriver } };
  const forwarded_props = { ara: { coDriver: { ...coDriver } } };
  pinCoDriverView({ forwardedProps, forwarded_props }, 'win-owned');
  expect(forwardedProps.ara.coDriver).toEqual({ moduleId: 'fleet', pageRev: 6, viewId: 'win-owned' });
  expect(forwarded_props.ara.coDriver.viewId).toBe('win-owned');
  expect(() => pinCoDriverView({ forwardedProps }, undefined)).toThrow('managed window');
  expect(() => pinCoDriverView({ messages: [] }, undefined)).not.toThrow();
});

it('surfaces the server detail and stale CoDriver conflict code to the renderer', async () => {
  const vault = new CredentialVault({ defaultServerUrl: 'http://127.0.0.1:18099' });
  const proxy = new AraMainTransport(vault, async () =>
    Response.json({ code: 'stale_page_rev', detail: 'The selected record changed.' }, { status: 409 }));
  const error = await new Promise<unknown[]>((resolve) => {
    proxy.openSseStream({
      method: 'POST', path: '/ag-ui', body: {}, onEvent: () => {},
      onError: (...args) => resolve(args),
    });
  });
  expect(error).toEqual(['The selected record changed.', 409, 'stale_page_rev']);
});
