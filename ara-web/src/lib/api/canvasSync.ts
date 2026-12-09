import type { ThreadSurfacesProjection } from '../types';
import { type AGUIRequestOptions, request, requireAuthorization, requireSuccess } from './http';

// Canvas calls the always-loaded shell makes (projection resync, co-presence). Mutations live in
// `canvas.ts`, which only the lazy Canvas runtime imports.

export async function fetchThreadSurfaces(
  opts: AGUIRequestOptions,
  threadId: string,
): Promise<ThreadSurfacesProjection> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/surfaces`, {
    headers: { Accept: 'application/json' },
  });
  requireAuthorization(resp);
  await requireSuccess(resp, true);
  return (await resp.json()) as ThreadSurfacesProjection;
}

export async function postCanvasPresence(
  opts: AGUIRequestOptions,
  threadId: string,
  body: {
    activePageId?: string | null;
    focusedInstanceId?: string | null;
    clientId: string;
    clientKind: 'web' | 'app' | 'tui' | 'other';
    leaving?: boolean;
  },
): Promise<void> {
  const resp = await request(opts, `/threads/${encodeURIComponent(threadId)}/canvas/presence`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(body),
  });
  requireAuthorization(resp);
}
