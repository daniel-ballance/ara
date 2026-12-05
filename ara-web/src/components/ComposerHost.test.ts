import { render } from 'svelte/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ComposerHost, { decideComposerEnterAction } from './ComposerHost.svelte';

function makeComposerProps() {
  const noop = () => {};
  return {
    draft: '',
    isRunning: false,
    connected: true,
    modelLabel: 'chatgpt:gpt-6-luna',
    modelDisplayName: 'GPT-6 Luna (ChatGPT)',
    reasoningEffort: 'high' as const,
    permissionMode: 'auto' as const,
    commands: [],
    workspaceFiles: [],
    statusChips: [],
    usage: {
      totalTokens: 0,
      inputTokens: 0,
      outputTokens: 0,
      lastInputTokens: 0,
      reasoningTokens: 0,
      cachedInputTokens: 0,
    },
    contextWindow: 400_000,
    interrupts: [],
    askUser: null,
    queue: [],
    onDraftChange: noop,
    onSubmit: noop,
    onCancel: noop,
    onOpenModelPicker: noop,
    onSetReasoningEffort: noop,
    onSetPermissionMode: noop,
    onInterruptDecision: noop,
    onAskUserSubmit: noop,
  };
}

describe('decideComposerEnterAction', () => {
  it('inserts a newline on plain Return for touch-keyboard-primary devices', () => {
    expect(
      decideComposerEnterAction({ key: 'Enter', shiftKey: false, touchKeyboardPrimary: true }),
    ).toBe('newline');
    expect(
      decideComposerEnterAction({ key: 'Enter', shiftKey: true, touchKeyboardPrimary: true }),
    ).toBe('newline');
  });

  it('still allows Cmd/Ctrl+Enter to submit on touch-primary devices with a Bluetooth keyboard', () => {
    expect(
      decideComposerEnterAction({
        key: 'Enter',
        shiftKey: false,
        metaKey: true,
        touchKeyboardPrimary: true,
      }),
    ).toBe('submit-steer');
    expect(
      decideComposerEnterAction({
        key: 'Enter',
        shiftKey: false,
        ctrlKey: true,
        altKey: true,
        touchKeyboardPrimary: true,
      }),
    ).toBe('submit-followup');
  });

  it('submits on Enter and inserts newline on Shift+Enter for hardware keyboards', () => {
    expect(
      decideComposerEnterAction({ key: 'Enter', shiftKey: false, touchKeyboardPrimary: false }),
    ).toBe('submit-steer');
    expect(
      decideComposerEnterAction({
        key: 'Enter',
        shiftKey: false,
        altKey: true,
        touchKeyboardPrimary: false,
      }),
    ).toBe('submit-followup');
    expect(
      decideComposerEnterAction({ key: 'Enter', shiftKey: true, touchKeyboardPrimary: false }),
    ).toBe('newline');
  });

  it('never submits during IME composition (isComposing or Safari keyCode 229)', () => {
    expect(
      decideComposerEnterAction({
        key: 'Enter',
        shiftKey: false,
        isComposing: true,
        touchKeyboardPrimary: false,
      }),
    ).toBe('ignore');
    expect(
      decideComposerEnterAction({
        key: 'Enter',
        shiftKey: false,
        keyCode: 229,
        touchKeyboardPrimary: false,
      }),
    ).toBe('ignore');
  });
});

describe('ComposerHost markup and accessibility', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders enterkeyhint="send" on desktop and hides the duplicate file input from a11y', () => {
    const { body } = render(ComposerHost, { props: makeComposerProps() });
    expect(body).toContain('enterkeyhint="send"');
    // Only the visible attach button should carry the accessible name, not the hidden <input type="file">.
    expect(body.match(/aria-label="Attach images or files"/g)).toHaveLength(1);
    expect(body).toMatch(/<input[^>]*type="file"[^>]*hidden/);
    // Effort & permission menus expose explicit role="menu" parent for menuitemradio children.
    expect(body.match(/role="menu"/g)).toHaveLength(2);
    // Menus do not carry the old workspace-sheet class that forced bottom sheets in desktop split view.
    expect(body).not.toContain('workspace-sheet');
  });

  it('renders enterkeyhint="enter" and omits keyboard shortcut hints on touch-only devices', () => {
    vi.stubGlobal('window', {
      matchMedia: (query: string) => ({
        matches: query.includes('pointer: coarse') || query.includes('hover: none'),
        media: query,
        addEventListener: () => {},
        removeEventListener: () => {},
      }),
    });
    const { body } = render(ComposerHost, { props: makeComposerProps() });
    expect(body).toContain('enterkeyhint="enter"');
    expect(body).not.toContain('⌘⇧M');
    expect(body).not.toContain('Enter to send');
  });

  it('marks idle empty composer as compact-idle eligible and expands when a draft or run is active', () => {
    const idle = render(ComposerHost, { props: makeComposerProps() }).body;
    expect(idle).toContain('data-compact-idle="true"');
    expect(idle).toContain('aria-label="Composer options (GPT-6 Luna, High, Auto)"');

    const withDraft = render(ComposerHost, {
      props: { ...makeComposerProps(), draft: 'Hello' },
    }).body;
    expect(withDraft).not.toContain('data-compact-idle="true"');

    const running = render(ComposerHost, {
      props: { ...makeComposerProps(), isRunning: true },
    }).body;
    expect(running).not.toContain('data-compact-idle="true"');
  });
});
