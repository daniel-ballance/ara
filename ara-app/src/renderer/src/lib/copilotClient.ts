import type { AraAppBridge } from '../../../shared/ipc';

export async function createChatSession(
  bridge: AraAppBridge,
  identity?: { sessionId: string; title: string },
): Promise<string | null> {
  const response = await bridge.request<{ summary?: { session_id?: string }; session_id?: string; id?: string }>({
    method: 'POST', path: '/sessions', body: identity ?? {},
  });
  if (!response.ok) throw new Error(response.error || 'Could not create an Ara session.');
  return response.data?.summary?.session_id ?? response.data?.session_id ?? response.data?.id ?? null;
}

function encodeId(id: string): string {
  return Array.from(new TextEncoder().encode(id), (byte) => byte.toString(16).padStart(2, '0')).join('');
}

export function codriverThreadId(moduleId: string, viewId: string): string {
  const module = /^[A-Za-z0-9][A-Za-z0-9_-]*$/.test(moduleId) ? moduleId : `_${encodeId(moduleId)}`;
  const view = /^win-[A-Za-z0-9]+$/.test(viewId) ? viewId : `view_${encodeId(viewId)}`;
  return `codriver-${module}-${view}`;
}
