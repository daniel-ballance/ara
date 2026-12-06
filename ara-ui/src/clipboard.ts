function legacyCopyToClipboard(text: string): boolean {
  if (typeof document === 'undefined' || !document.body) return false;
  const previousFocus =
    document.activeElement instanceof HTMLElement ? document.activeElement : null;
  const field = document.createElement('textarea');
  field.value = text;
  field.setAttribute('readonly', '');
  field.setAttribute('aria-hidden', 'true');
  field.style.cssText =
    'position:fixed;inset-block-start:0;inset-inline-start:0;inline-size:1px;block-size:1px;opacity:0;pointer-events:none;';
  const container = previousFocus?.closest('dialog[open]') ?? document.body;
  container.append(field);
  try {
    field.select();
    field.setSelectionRange(0, text.length);
    return typeof document.execCommand === 'function' && document.execCommand('copy');
  } catch {
    return false;
  } finally {
    field.remove();
    previousFocus?.focus({ preventScroll: true });
  }
}

/**
 * Copy text to the clipboard using the Async Clipboard API with a safe
 * textarea + `execCommand('copy')` fallback. Never throws or rejects.
 */
export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Clipboard write permission may be denied or unavailable in non-secure origins; fall back.
    }
  }
  return legacyCopyToClipboard(text);
}
