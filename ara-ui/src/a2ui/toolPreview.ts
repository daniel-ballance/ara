/** Project a tool's dry run into the common Web and Electron confirmation fields. */
export function formatToolPreview(raw?: Record<string, unknown> | null) {
  if (!raw || typeof raw !== 'object') return null;
  const summary = typeof raw.summary === 'string' ? raw.summary : null;
  const willPause = raw.will_pause === true;
  const rawTargets = Array.isArray(raw.targets)
    ? raw.targets
    : Array.isArray(raw.devices)
      ? raw.devices
      : [];
  const targets = rawTargets
    .filter((t): t is Record<string, unknown> => Boolean(t && typeof t === 'object'))
    .slice(0, 12)
    .map((t) => ({
      id: String(t.id ?? t.device_id ?? ''),
      name: String(t.name ?? t.label ?? t.id ?? ''),
      status: typeof t.current_status === 'string'
        ? t.current_status
        : typeof t.status === 'string'
          ? t.status
          : null,
    }));
  const totalTargetCount = rawTargets.length;
  return { summary, willPause, targets, totalTargetCount };
}
