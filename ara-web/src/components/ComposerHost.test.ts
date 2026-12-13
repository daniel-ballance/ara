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
    // The paperclip owns the accessible name.
    expect(body.match(/aria-label="Attach images or files"/g)).toHaveLength(1);
    expect(body).toMatch(/<input[^>]*type="file"[^>]*hidden/);
    // Effort & permission pills ship only their triggers; each menu mounts lazily on first open.
    expect(body.match(/aria-haspopup="menu"/g)).toHaveLength(2);
    expect(body).not.toContain('role="menu"');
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

  it('exposes model and effort beside the prompt and keeps status in options', () => {
    for (const isRunning of [false, true]) {
      const { body } = render(ComposerHost, { props: {
        ...makeComposerProps(), draft: 'Hello', isRunning,
        statusChips: [{ id: 'mcp-servers', label: 'mcp:1/1', tone: 'success' }],
      } });
      const [row, options] = body.split('<dialog');
      expect(row).toContain('aria-label="Composer options (Auto)"');
      expect(row).not.toContain('mcp:1/1');
      expect(row).toContain('Switch model');
      expect(row).toContain('Reasoning effort: High');
      expect(row).toContain('Attach images or files');
      expect(options).toContain('mcp:1/1');
      expect(options).not.toContain('Switch model');
      expect(row).toContain(isRunning ? 'Steer running turn' : 'Send message');
      if (isRunning) expect(row).toContain('Stop generation');
    }
  });

  it('keeps permission overrides, context pressure and plugin failures visible without opening options', () => {
    const props = makeComposerProps();
    const { body } = render(ComposerHost, { props: {
      ...props, permissionMode: 'read-only',
      usage: { ...props.usage, totalTokens: 330000, lastInputTokens: 320000 },
      statusChips: [{ id: 'mcp-servers', label: 'mcp:0/1 (1 err)', tone: 'error' }],
    } });
    const [row] = body.split('<dialog');
    expect(row).toContain('mcp:0/1 (1 err)');
    expect(row).toContain('80% context used');
    expect(row).toMatch(/>Read.only</i);
  });
});
