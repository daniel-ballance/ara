import type { ContextFileEntry, ContextSnapshot } from '../types';
import { type AGUIRequestOptions, HttpStatusError, readErrorDetail, request, requireAuthorization } from './http';

function contextPath(suffix: string, threadId?: string, params = new URLSearchParams()): string {
  if (threadId) params.set('threadId', threadId);
  return `/context${suffix}${params.size ? `?${params}` : ''}`;
}

export async function contextRequest(
  opts: AGUIRequestOptions,
  path: string,
  init: RequestInit = {},
  headers?: Record<string, string>,
  acceptConflict = false,
): Promise<Response> {
  const response = await request(opts, path, {
    ...init,
    headers: headers,
  });
  requireAuthorization(response);
  if (!response.ok && !(acceptConflict && response.status === 409)) {
    throw new HttpStatusError(response.status, await readErrorDetail(response));
  }
  return response;
}

export async function fetchContext(opts: AGUIRequestOptions, threadId?: string): Promise<ContextSnapshot> {
  return (await contextRequest(opts, contextPath('', threadId))).json();
}

export class InstructionsConflict extends Error {
  constructor(readonly currentRevision: string, readonly content: string) {
    super('Agent instructions changed.');
  }
}

export async function patchContextInstructions(
  opts: AGUIRequestOptions, content: string, expectedRevision?: string, threadId?: string,
): Promise<{ content: string; revision: string }> {
  const response = await contextRequest(opts, contextPath('/instructions', threadId), {
    method: 'PATCH',
    body: JSON.stringify({ content, expectedRevision }),
  }, { 'Content-Type': 'application/json' }, true);
  const result = await response.json();
  if (response.status === 409) throw new InstructionsConflict(result.currentRevision, result.content);
  return result;
}

export async function uploadContextFile(
  opts: AGUIRequestOptions, file: File, threadId?: string, onConflict: 'rename' | 'replace' | 'error' = 'rename',
): Promise<ContextFileEntry> {
  const path = contextPath('/uploads', threadId, new URLSearchParams({ filename: file.name, onConflict }));
  return (await contextRequest(opts, path, { method: 'POST', body: file })).json();
}

export async function deleteContextUpload(opts: AGUIRequestOptions, name: string, threadId?: string): Promise<void> {
  await contextRequest(opts, contextPath(`/uploads/${encodeURIComponent(name)}`, threadId), { method: 'DELETE' });
}

function contextFilePath(kind: 'uploads' | 'artifacts', name: string, threadId?: string): string {
  return contextPath(`/${kind}/${name.split('/').map(encodeURIComponent).join('/')}`, threadId);
}

export async function fetchContextFileBlob(
  opts: AGUIRequestOptions, kind: 'uploads' | 'artifacts', name: string, threadId?: string,
): Promise<Blob> {
  return (await contextRequest(opts, contextFilePath(kind, name, threadId))).blob();
}

export async function fetchContextFileText(
  opts: AGUIRequestOptions, kind: 'uploads' | 'artifacts', name: string, threadId?: string,
): Promise<string> {
  const response = await contextRequest(opts, contextFilePath(kind, name, threadId));
  const reader = response.body?.getReader();
  if (!reader) return '';
  const decoder = new TextDecoder();
  let available = 512 * 1024;
  let text = '';
  try {
    while (available > 0) {
      const { done, value } = await reader.read();
      if (done) break;
      if (value.byteLength <= available) {
        text += decoder.decode(value, { stream: true });
        available -= value.byteLength;
      } else {
        // Trim any incomplete trailing UTF-8 multibyte sequence at the truncation cut.
        let end = available;
        let cont = 0;
        while (end > 0 && (value[end - 1] & 0xc0) === 0x80) {
          end -= 1;
          cont += 1;
        }
        if (end > 0) {
          const lead = value[end - 1];
          const expected =
            (lead & 0x80) === 0 ? 1
            : (lead & 0xe0) === 0xc0 ? 2
            : (lead & 0xf0) === 0xe0 ? 3
            : (lead & 0xf8) === 0xf0 ? 4
            : 1;
          if (cont + 1 < expected) {
            end -= 1;
          }
        }
        text += decoder.decode(value.subarray(0, end), { stream: false });
        return text;
      }
    }
    return text + decoder.decode();
  } finally {
    await reader.cancel();
    reader.releaseLock();
  }
}
