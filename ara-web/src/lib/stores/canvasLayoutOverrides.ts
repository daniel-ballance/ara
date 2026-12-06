/** URL query overrides for the web layout (`?layout=canvas-first&canvas=<name>`). */
export function parseWebLayoutOverrides(): {
  layout: 'chat-first' | 'canvas-first' | null;
  canvas: string | null;
} {
  if (typeof window === 'undefined') return { layout: null, canvas: null };
  try {
    const params = new URLSearchParams(window.location.search);
    const rawLayout = params.get('layout') || params.get('mode');
    const layout =
      rawLayout === 'canvas-first' || rawLayout === 'app'
        ? 'canvas-first'
        : rawLayout === 'chat-first' || rawLayout === 'chat'
          ? 'chat-first'
          : null;
    const rawCanvas = params.get('canvas')?.trim() || null;
    return { layout, canvas: rawCanvas };
  } catch {
    return { layout: null, canvas: null };
  }
}
