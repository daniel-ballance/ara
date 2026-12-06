import type { AraAppBridge } from '../../../shared/ipc';
import type { AuditEntryRecord, LogBufferState } from './appTypes';

export async function fetchAuditEntries(
  bridge: AraAppBridge,
  limit = 80,
): Promise<AuditEntryRecord[] | null> {
  const res = await bridge.request<{ entries?: AuditEntryRecord[] }>({
    path: `/runtime/audit?limit=${limit}`,
  });
  return res.ok && Array.isArray(res.data?.entries) ? res.data.entries : null;
}

export async function fetchLogStreamBatch(
  bridge: AraAppBridge,
  streamId: string,
  afterSeq: number,
  prev?: LogBufferState,
): Promise<LogBufferState | null> {
  const res = await bridge.request<{
    lines?: LogBufferState['lines'];
    gap?: LogBufferState['gap'];
    latestSeq?: number;
  }>({
    path: `/streams/logs/${encodeURIComponent(streamId)}?after_seq=${afterSeq}&limit=500`,
  });
  if (!res.ok || !res.data) return null;
  const incoming = Array.isArray(res.data.lines) ? res.data.lines : [];
  const lines = afterSeq > 0 && prev && !res.data.gap ? [...prev.lines, ...incoming] : incoming;
  return {
    lines,
    gap: res.data.gap ?? null,
    latestSeq: res.data.latestSeq ?? (lines.at(-1)?.seq ?? 0),
  };
}
