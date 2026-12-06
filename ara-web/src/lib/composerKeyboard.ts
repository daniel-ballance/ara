export interface ComposerEnterContext {
  key: string;
  shiftKey: boolean;
  metaKey?: boolean;
  ctrlKey?: boolean;
  altKey?: boolean;
  isComposing?: boolean;
  keyCode?: number;
  touchKeyboardPrimary: boolean;
}

/**
 * Decide how Enter behaves in the composer textarea.
 *
 * - Touch-keyboard-primary devices (phones, touch-only iPads, or any coarse-pointer
 *   device while the soft keyboard is open): plain Return inserts a newline so users
 *   never send half-finished messages; Cmd/Ctrl+Enter still submits (for plain
 *   Bluetooth keyboards on iPad) and the Send button submits.
 * - Hardware keyboards (desktops, laptops, and iPads with a fine-pointer trackpad/mouse
 *   such as Magic Keyboard while the soft keyboard is closed): Enter submits,
 *   Shift+Enter inserts a newline, Alt+Enter queues a follow-up.
 */
export function decideComposerEnterAction(
  ctx: ComposerEnterContext,
): 'ignore' | 'newline' | 'submit-steer' | 'submit-followup' {
  if (ctx.isComposing || ctx.keyCode === 229) return 'ignore';
  if (ctx.key !== 'Enter') return 'ignore';
  if (ctx.touchKeyboardPrimary) {
    if (ctx.metaKey || ctx.ctrlKey) {
      return ctx.altKey ? 'submit-followup' : 'submit-steer';
    }
    return 'newline';
  }
  if (ctx.shiftKey) return 'newline';
  return ctx.altKey ? 'submit-followup' : 'submit-steer';
}
