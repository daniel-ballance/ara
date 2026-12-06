import { createRawSnippet } from 'svelte';
import { render } from 'svelte/server';
import { describe, expect, it, vi } from 'vitest';
import { lazyImport } from '../lib/lazyImport.svelte';
import {
  lazyCommandPalette,
  lazyGroupTimelineRows,
  lazyInterruptCards,
  lazyMessageRow,
  lazySettingsDialog,
  preloadTranscript,
} from '../lib/lazyComponents';
import type { ShellOverlayState } from '../lib/shellEvents';
import ComposerHost from './ComposerHost.svelte';
import ShellOverlays from './ShellOverlays.svelte';

describe('lazyImport', () => {
  it('imports once, shares the in-flight promise, then exposes the value synchronously', async () => {
    const loader = vi.fn(async () => 'chunk');
    const handle = lazyImport(loader);
    expect(handle.current).toBeNull();
    const [a, b] = await Promise.all([handle.load(), handle.load()]);
    expect([a, b, handle.current]).toEqual(['chunk', 'chunk', 'chunk']);
    await handle.load();
    expect(loader).toHaveBeenCalledTimes(1);
  });

  it('retries a failed import (e.g. a chunk pruned by a redeploy) on the next load', async () => {
    const loader = vi.fn().mockRejectedValueOnce(new Error('404')).mockResolvedValueOnce('ok');
    const handle = lazyImport(loader);
    await expect(handle.load()).rejects.toThrow('404');
    expect(handle.current).toBeNull();
    await expect(handle.load()).resolves.toBe('ok');
    expect(loader).toHaveBeenCalledTimes(2);
  });
});

function overlayProps(overlays: Partial<ShellOverlayState>) {
  const noop = () => {};
  return {
    overlays: {
      modelDialogOpen: false, settingsDialogOpen: false, addProjectDialogOpen: false, paletteOpen: false,
      ...overlays,
    },
    sidebar: createRawSnippet(() => ({ render: () => '<div class="test-sidebar"></div>' })),
    allWorkExpanded: false, hasMessages: false, activeSettled: false, canSettleThread: false,
    focusComposer: noop, openModelPicker: noop, handleSubmitPrompt: noop, toggleAllWork: noop,
    toggleSettleActiveThread: noop,
  };
}

describe('lazy overlays', () => {
  it('render nothing for closed overlays, even once their chunk is cached', async () => {
    await Promise.all([lazyCommandPalette.load(), lazySettingsDialog.load()]);
    const { body } = render(ShellOverlays, { props: overlayProps({}) });
    expect(body).toContain('test-sidebar');
    expect(body).not.toContain('aria-label="Command palette"');
    expect(body).not.toContain('settings-dialog-title');
  });

  it('mount the opened overlay once its chunk has loaded', async () => {
    await lazyCommandPalette.load();
    const { body } = render(ShellOverlays, { props: overlayProps({ paletteOpen: true }) });
    expect(body).toContain('aria-label="Command palette"');
    expect(body).not.toContain('settings-dialog-title');
    const settings = render(ShellOverlays, { props: overlayProps({ settingsDialogOpen: true }) }).body;
    expect(settings).toContain('settings-dialog-title');
  });
});

function composerProps(askUser: { request_id: string; questions: { question: string; options: [] }[] } | null) {
  const noop = () => {};
  return {
    draft: '', isRunning: false, connected: true, modelLabel: 'chatgpt:gpt-6-luna',
    modelDisplayName: 'GPT-6 Luna (ChatGPT)', reasoningEffort: 'high' as const, permissionMode: 'auto' as const,
    commands: [], workspaceFiles: [], statusChips: [],
    usage: { totalTokens: 0, inputTokens: 0, outputTokens: 0, lastInputTokens: 0, reasoningTokens: 0, cachedInputTokens: 0 },
    contextWindow: 400_000, interrupts: [], askUser, queue: [],
    onDraftChange: noop, onSubmit: noop, onCancel: noop, onOpenModelPicker: noop, onSetReasoningEffort: noop,
    onSetPermissionMode: noop, onInterruptDecision: noop, onAskUserSubmit: noop,
  };
}

describe('lazy composer & transcript', () => {
  it('mounts interrupt cards only while an approval or question is pending', async () => {
    await lazyInterruptCards.load();
    expect(render(ComposerHost, { props: composerProps(null) }).body).not.toContain('Pick a color?');
    const pending = composerProps({ request_id: 'q1', questions: [{ question: 'Pick a color?', options: [] }] });
    expect(render(ComposerHost, { props: pending }).body).toContain('Pick a color?');
  });

  it('warms row grouping and message rows together before the first row renders', async () => {
    preloadTranscript();
    await vi.waitFor(() => expect(lazyGroupTimelineRows.current && lazyMessageRow.current).toBeTruthy());
    const rows = lazyGroupTimelineRows.current?.(
      [{ kind: 'user', id: 'u1', text: 'hi' }, { kind: 'assistant', id: 'a1', text: '**hello**', done: true }],
      false,
    );
    expect(rows?.map((row) => row.rowKind)).toEqual(['message', 'message']);
  });
});
