<script lang="ts">
  import type { CommandSpec, StatusChip, UsageTotals } from '../lib/types';

  interface Props {
    isRunning: boolean;
    connected: boolean;
    commands: CommandSpec[];
    statusChips: StatusChip[];
    usage: UsageTotals;
    contextWindow: number | null;
    onSubmit: (text: string) => void;
    onCancel: () => void;
  }

  let {
    isRunning,
    connected,
    commands,
    statusChips,
    usage,
    contextWindow,
    onSubmit,
    onCancel,
  }: Props = $props();

  let draft = $state('');
  let formEl: HTMLFormElement | undefined = $state();

  const slashSuggestions = $derived.by(() => {
    if (!draft.startsWith('/')) return [];
    const query = draft.slice(1).split(/\s+/, 1)[0].toLowerCase();
    const builtins: CommandSpec[] = [
      { name: '/new', description: 'Start a fresh session' },
      { name: '/clear', description: 'Clear the current transcript' },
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
      .slice(0, 6);
  });

  const contextUsageLabel = $derived.by(() => {
    if (usage.totalTokens <= 0) return null;
    const total = formatTokens(usage.totalTokens);
    if (contextWindow && usage.lastInputTokens > 0) {
      const pct = Math.min(100, Math.round((usage.lastInputTokens / contextWindow) * 100));
      return `${total} tok · ${pct}% ctx`;
    }
    return `${total} tok`;
  });

  function formatTokens(n: number): string {
    if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
    if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
    return String(n);
  }

  function handleKeydown(event: KeyboardEvent) {
    if (event.key === 'Enter' && !event.shiftKey) {
      event.preventDefault();
      // IME-safe enter-to-submit (handles Safari WebKit bug 165004 via keyCode === 229).
      if (event.isComposing || event.keyCode === 229) {
        return;
      }
      if (!isRunning && draft.trim()) {
        formEl?.requestSubmit();
      }
    }
  }

  function handleSubmit(event: SubmitEvent) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || isRunning) return;
    draft = '';
    onSubmit(text);
  }
</script>

<div class="composer-inner">
  {#if slashSuggestions.length > 0}
    <div class="slash-bar" role="region" aria-label="Slash command suggestions">
      {#each slashSuggestions as cmd}
        <button
          type="button"
          class="slash-pill"
          onclick={() => {
            draft = `${cmd.name} `;
          }}
        >
          <span class="slash-name">{cmd.name}</span>
          {#if cmd.description}
            <span class="slash-desc">{cmd.description}</span>
          {/if}
        </button>
      {/each}
    </div>
  {/if}

  <form bind:this={formEl} class="composer-box" onsubmit={handleSubmit}>
    <label for="ara-prompt-input" class="visually-hidden">
      Message Ara or enter a slash command
    </label>
    <textarea
      id="ara-prompt-input"
      class="composer-textarea"
      bind:value={draft}
      onkeydown={handleKeydown}
      disabled={!connected}
      placeholder={connected
        ? 'Ask Ara to inspect, edit, or run code… (Enter to send, Shift+Enter for newline)'
        : 'Connect to an Ara server to start chatting…'}
    ></textarea>

    <div class="composer-footer">
      <div class="composer-meta">
        {#if contextUsageLabel}
          <span class="chip" data-tone="muted">{contextUsageLabel}</span>
        {/if}
        {#each statusChips as chip}
          <span class="chip" data-tone={chip.tone}>{chip.label}</span>
        {/each}
      </div>

      <div class="composer-actions">
        {#if isRunning}
          <button type="button" class="btn btn-danger" onclick={onCancel}>
            Stop
          </button>
        {:else}
          <button
            type="submit"
            class="btn btn-primary"
            disabled={!connected || !draft.trim()}
          >
            Send
          </button>
        {/if}
      </div>
    </div>
  </form>
</div>

<style>
  .slash-bar {
    display: flex;
    flex-wrap: wrap;
    gap: 0.35rem;
  }

  .slash-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    padding: 0.25rem 0.6rem;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--surface);
    font-size: 0.8rem;
    cursor: pointer;
  }

  .slash-pill:hover {
    background: var(--surface-hover);
    border-color: var(--accent);
  }

  .slash-name {
    font-family: var(--font-mono);
    font-weight: 600;
    color: var(--accent);
  }

  .slash-desc {
    color: var(--fg-muted);
  }

  .composer-box {
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-lg);
    background: var(--surface);
    padding: 0.65rem 0.8rem 0.55rem;
    box-shadow: var(--shadow-sm);
    display: flex;
    flex-direction: column;
    gap: 0.45rem;
  }

  .composer-box:focus-within {
    border-color: var(--accent);
  }

  .composer-footer {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.5rem;
  }

  .composer-meta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.35rem;
    min-inline-size: 0;
  }

  .composer-actions {
    display: flex;
    align-items: center;
    gap: 0.4rem;
    margin-inline-start: auto;
  }
</style>
