<script lang="ts">
  import { formatTokens } from '../lib/timeline';
  import type {
    AskUserPrompt,
    CommandSpec,
    InterruptDecision,
    InterruptPrompt,
    StatusChip,
    UsageTotals,
  } from '../lib/types';
  import Icon from './Icon.svelte';
  import InterruptCards from './InterruptCards.svelte';

  interface Props {
    draft: string;
    isRunning: boolean;
    connected: boolean;
    modelLabel: string;
    permissionMode: string;
    commands: CommandSpec[];
    statusChips: StatusChip[];
    usage: UsageTotals;
    contextWindow: number | null;
    interrupts: InterruptPrompt[];
    askUser: AskUserPrompt | null;
    onDraftChange: (next: string) => void;
    onSubmit: (text: string) => void;
    onCancel: () => void;
    onOpenModelPicker: () => void;
    onInterruptDecision: (decisions: InterruptDecision[]) => void;
    onAskUserSubmit: (
      requestId: string,
      answers: Record<string, string[]>,
      customAnswers: Record<string, string>,
      cancelled: boolean,
    ) => void;
  }

  let {
    draft,
    isRunning,
    connected,
    modelLabel,
    permissionMode,
    commands,
    statusChips,
    usage,
    contextWindow,
    interrupts,
    askUser,
    onDraftChange,
    onSubmit,
    onCancel,
    onOpenModelPicker,
    onInterruptDecision,
    onAskUserSubmit,
  }: Props = $props();

  let formEl: HTMLFormElement | undefined = $state();
  let textareaEl: HTMLTextAreaElement | undefined = $state();
  let activeSlashIdx = $state(0);
  let slashDismissed = $state(false);

  const slashSuggestions = $derived.by(() => {
    if (slashDismissed || !draft.startsWith('/') || draft.includes(' ')) return [];
    const query = draft.slice(1).toLowerCase();
    const builtins: CommandSpec[] = [
      { name: '/new', description: 'Start a fresh session' },
      { name: '/clear', description: 'Clear the active transcript' },
      { name: '/reload', description: 'Hot-reload core plugins and commands' },
    ];
    const all = [...commands, ...builtins];
    const seen = new Set<string>();
    return all
      .filter((c) => {
        const key = c.name.toLowerCase();
        if (seen.has(key)) return false;
        seen.add(key);
        return key.slice(1).includes(query);
      })
      .slice(0, 7);
  });

  $effect(() => {
    // Re-open slash menu whenever draft changes back to a slash prefix.
    if (draft.startsWith('/')) {
      slashDismissed = false;
    }
    if (activeSlashIdx >= slashSuggestions.length) {
      activeSlashIdx = 0;
    }
  });

  const contextMetrics = $derived.by(() => {
    if (usage.totalTokens <= 0) return null;
    const total = formatTokens(usage.totalTokens);
    const pct =
      contextWindow && usage.lastInputTokens > 0
        ? Math.min(100, Math.round((usage.lastInputTokens / contextWindow) * 100))
        : null;
    return { total, pct, warn: pct !== null && pct >= 80 };
  });

  export function focusInput() {
    textareaEl?.focus();
  }

  export function closeSlashMenu(): boolean {
    if (slashSuggestions.length > 0 && !slashDismissed) {
      slashDismissed = true;
      return true;
    }
    return false;
  }

  function applySlash(cmd: CommandSpec, executeDirectly = false) {
    slashDismissed = true;
    if (executeDirectly) {
      onDraftChange('');
      onSubmit(cmd.name);
      return;
    }
    onDraftChange(`${cmd.name} `);
    textareaEl?.focus();
  }

  function handleKeydown(event: KeyboardEvent) {
    // IME-safe check before acting on navigation or Enter.
    if (event.isComposing || event.keyCode === 229) return;

    if (slashSuggestions.length > 0) {
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        activeSlashIdx = (activeSlashIdx + 1) % slashSuggestions.length;
        return;
      }
      if (event.key === 'ArrowUp') {
        event.preventDefault();
        activeSlashIdx = (activeSlashIdx - 1 + slashSuggestions.length) % slashSuggestions.length;
        return;
      }
      if (event.key === 'Tab') {
        event.preventDefault();
        const picked = slashSuggestions[activeSlashIdx];
        if (picked) applySlash(picked, false);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        slashDismissed = true;
        return;
      }
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        const picked = slashSuggestions[activeSlashIdx];
        if (picked) applySlash(picked, true);
        return;
      }
    }

    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      if (!isRunning && draft.trim()) {
        formEl?.requestSubmit();
      }
    }
  }

  function handleSubmit(event: SubmitEvent) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || isRunning) return;
    slashDismissed = false;
    onDraftChange('');
    onSubmit(text);
  }
</script>

<div class="composer-inner" data-slot="composer-host">
  <InterruptCards
    {interrupts}
    {askUser}
    {isRunning}
    {onInterruptDecision}
    {onAskUserSubmit}
  />

  {#if slashSuggestions.length > 0}
    <div class="slash-popover" role="listbox" aria-label="Slash commands">
      {#each slashSuggestions as cmd, idx (cmd.name)}
        <button
          type="button"
          role="option"
          aria-selected={idx === activeSlashIdx}
          class="slash-row"
          data-active={idx === activeSlashIdx}
          onmouseenter={() => {
            activeSlashIdx = idx;
          }}
          onclick={() => applySlash(cmd, true)}
        >
          <span class="slash-name">{cmd.name}</span>
          {#if cmd.description}
            <span class="slash-desc">{cmd.description}</span>
          {/if}
        </button>
      {/each}
    </div>
  {/if}

  <form
    bind:this={formEl}
    class="composer-box"
    data-chat-composer-form=""
    onsubmit={handleSubmit}
  >
    <label for="ara-prompt-input" class="visually-hidden">
      Message Ara or enter a slash command
    </label>
    <textarea
      bind:this={textareaEl}
      id="ara-prompt-input"
      class="composer-textarea"
      value={draft}
      oninput={(e) => onDraftChange((e.currentTarget as HTMLTextAreaElement).value)}
      onkeydown={handleKeydown}
      disabled={!connected}
      placeholder={connected ? 'Ask Ara anything…' : 'Connect to an Ara server…'}
    ></textarea>

    <div class="composer-footer">
      <div class="composer-controls-left">
        <button
          type="button"
          class="btn btn-ghost btn-sm model-pill"
          onclick={onOpenModelPicker}
          disabled={!connected || isRunning}
          title="Switch model (⌘⇧M)"
        >
          <span class="model-pill-text">{modelLabel}</span>
          <Icon name="chevron-down" size={12} />
        </button>

        <span
          class="perm-pill"
          title="Server permission policy: {permissionMode} (configured by ara serve)"
        >
          <Icon name="shield" size={12} />
          <span>{permissionMode}</span>
        </span>

        {#if contextMetrics}
          <span
            class="ctx-meter"
            data-warn={contextMetrics.warn}
            title={contextWindow
              ? `${usage.lastInputTokens.toLocaleString()} / ${contextWindow.toLocaleString()} context tokens (${usage.totalTokens.toLocaleString()} session total)`
              : `${usage.totalTokens.toLocaleString()} tokens used`}
          >
            {#if contextMetrics.pct !== null}
              <svg class="ctx-ring" width="14" height="14" viewBox="0 0 16 16" aria-hidden="true">
                <circle class="ctx-track" cx="8" cy="8" r="6" />
                <circle
                  class="ctx-fill"
                  cx="8"
                  cy="8"
                  r="6"
                  stroke-dasharray={2 * Math.PI * 6}
                  stroke-dashoffset={2 * Math.PI * 6 * (1 - contextMetrics.pct / 100)}
                />
              </svg>
              <span class="ctx-text">{contextMetrics.pct}%</span>
              <span class="ctx-tok-extra">· {contextMetrics.total}</span>
            {:else}
              <span class="ctx-text">{contextMetrics.total} tok</span>
            {/if}
          </span>
        {/if}

        {#each statusChips as chip}
          <span class="chip" data-tone={chip.tone}>{chip.label}</span>
        {/each}
      </div>

      <div class="composer-controls-right">
        <span class="enter-hint">Enter to send</span>
        {#if isRunning}
          <button
            type="button"
            class="send-btn"
            data-mode="stop"
            onclick={onCancel}
            aria-label="Stop generation"
            title="Stop (Esc)"
          >
            <Icon name="square" size={11} />
          </button>
        {:else}
          <button
            type="submit"
            class="send-btn"
            disabled={!connected || !draft.trim()}
            aria-label="Send message"
            title="Send (Enter)"
          >
            <Icon name="arrow-up" size={16} />
          </button>
        {/if}
      </div>
    </div>
  </form>
</div>

<style>
  .slash-popover {
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface-overlay);
    box-shadow: var(--shadow-pop);
    padding: var(--sp-1);
    display: flex;
    flex-direction: column;
    gap: 1px;
  }

  .slash-row {
    display: flex;
    align-items: center;
    gap: var(--sp-3);
    min-block-size: var(--h-row);
    padding-inline: var(--sp-2);
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    text-align: start;
    cursor: pointer;
  }

  .slash-row[data-active='true'],
  .slash-row:hover {
    background: var(--wash-hover);
  }

  .slash-name {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--accent-text);
    flex-shrink: 0;
  }

  .slash-desc {
    font-size: var(--text-xs);
    color: var(--text-muted);
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .composer-box {
    background: var(--surface-raised);
    border: 1px solid var(--border);
    border-radius: var(--r-2xl);
    padding: var(--sp-3) var(--sp-2) var(--sp-2) var(--sp-4);
    box-shadow: var(--shadow-float);
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
    transition:
      border-color var(--dur-1) var(--ease-out),
      box-shadow var(--dur-1) var(--ease-out);
  }

  .composer-box:focus-within {
    border-color: var(--ring);
    box-shadow: var(--shadow-float), 0 0 0 3px var(--accent-surface);
  }

  .composer-footer {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
  }

  .composer-controls-left {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: var(--sp-1h);
    min-inline-size: 0;
  }

  .model-pill {
    max-inline-size: min(46vw, 17rem);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    color: var(--text-muted);
    padding-inline: var(--sp-2);
    margin-inline-start: calc(-1 * var(--sp-2));
  }

  .model-pill-text {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .perm-pill {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: var(--text-2xs);
    color: var(--text-muted);
    padding: 0.12rem 0.45rem;
    border-radius: var(--r-full);
    background: var(--wash-hover);
  }

  .ctx-meter {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .ctx-meter[data-warn='true'] {
    color: var(--warn-text);
  }

  .ctx-ring {
    transform: rotate(-90deg);
    flex-shrink: 0;
  }

  .ctx-track {
    fill: none;
    stroke: var(--border);
    stroke-width: 2;
  }

  .ctx-fill {
    fill: none;
    stroke: currentColor;
    stroke-width: 2;
    stroke-linecap: round;
  }

  .composer-controls-right {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    flex-shrink: 0;
  }

  .enter-hint {
    font-size: var(--text-2xs);
    color: var(--text-faint);
  }

  @container workspace (inline-size < 30rem) {
    .enter-hint,
    .ctx-tok-extra {
      display: none;
    }
  }

  .send-btn {
    inline-size: max(2rem, var(--target-size));
    block-size: max(2rem, var(--target-size));
    border: 0;
    border-radius: var(--r-full);
    display: inline-grid;
    place-items: center;
    background: var(--accent);
    color: var(--accent-ink);
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      scale var(--dur-1) var(--ease-out);
  }

  .send-btn:hover:not(:disabled) {
    background: color-mix(in oklab, var(--accent) 88%, var(--ink));
  }

  .send-btn:active:not(:disabled) {
    scale: 0.94;
  }

  .send-btn:disabled {
    background: var(--wash-press);
    color: var(--text-faint);
    cursor: default;
  }

  .send-btn[data-mode='stop'] {
    background: var(--ink);
    color: var(--canvas);
  }
</style>
