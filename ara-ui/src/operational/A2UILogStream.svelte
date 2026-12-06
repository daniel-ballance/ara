<script lang="ts">
  export interface LogStreamLine {
    seq: number;
    timestamp?: string;
    level?: string;
    message: string;
    taskId?: string;
  }

  export interface LogStreamGap {
    skippedFrom: number;
    skippedTo: number;
    missedCount: number;
  }

  interface Props {
    streamId: string;
    title?: string;
    lines?: LogStreamLine[];
    gap?: LogStreamGap | null;
    follow?: boolean;
    emptyMessage?: string;
    onBackfill?: (streamId: string, skippedFrom: number) => void;
    onRefresh?: (streamId: string) => void;
  }

  let {
    streamId,
    title = 'Live Log Stream',
    lines = [],
    gap = null,
    follow = true,
    emptyMessage = 'No log lines buffered.',
    onBackfill,
    onRefresh,
  }: Props = $props();

  const uid = $props.id();
  const levelSelectId = $derived(`${uid}-level`);
  const searchInputId = $derived(`${uid}-search`);

  let levelFilter = $state<'ALL' | 'INFO' | 'WARN' | 'ERROR'>('ALL');
  let searchQuery = $state('');
  let followOverride = $state<boolean | null>(null);
  const autoFollow = $derived(followOverride ?? follow);
  let viewportEl: HTMLDivElement | undefined = $state();

  const filteredLines = $derived.by(() => {
    const q = searchQuery.trim().toLowerCase();
    return (Array.isArray(lines) ? lines : []).filter((line) => {
      const lvl = (line.level || 'INFO').toUpperCase();
      if (levelFilter !== 'ALL' && lvl !== levelFilter) return false;
      if (q && !line.message.toLowerCase().includes(q) && !(line.taskId || '').toLowerCase().includes(q)) {
        return false;
      }
      return true;
    });
  });

  $effect(() => {
    const count = filteredLines.length;
    if (autoFollow && viewportEl && count > 0) {
      viewportEl.scrollTop = viewportEl.scrollHeight;
    }
  });
</script>

<section class="ls-wrap" data-stream-id={streamId} aria-label={title}>
  <header class="ls-head">
    <div class="ls-title-group">
      <strong class="ls-title">{title}</strong>
      <code class="ls-id">{streamId}</code>
      <span class="ls-count">{filteredLines.length} lines</span>
    </div>
    <div class="ls-controls">
      <label class="ls-field" for={levelSelectId}>
        <span class="ls-label">Level</span>
        <select id={levelSelectId} class="ls-select" bind:value={levelFilter}>
          <option value="ALL">All</option>
          <option value="INFO">Info</option>
          <option value="WARN">Warn</option>
          <option value="ERROR">Error</option>
        </select>
      </label>

      <label class="ls-field" for={searchInputId}>
        <span class="ls-label">Filter</span>
        <input
          id={searchInputId}
          type="search"
          class="ls-input"
          placeholder="Search message or task..."
          bind:value={searchQuery}
        />
      </label>

      <button
        type="button"
        class="ls-btn"
        aria-pressed={autoFollow}
        onclick={() => (followOverride = !autoFollow)}
      >
        {autoFollow ? 'Following' : 'Paused'}
      </button>

      {#if onRefresh}
        <button type="button" class="ls-btn" onclick={() => onRefresh(streamId)}>
          Refresh
        </button>
      {/if}
    </div>
  </header>

  {#if gap}
    <div class="ls-gap" role="status" data-testid="log-gap-banner">
      <span>
        Ring overflow: missed {gap.missedCount} line{gap.missedCount === 1 ? '' : 's'}
        (#{gap.skippedFrom}–#{gap.skippedTo}).
      </span>
      {#if onBackfill}
        <button
          type="button"
          class="ls-btn"
          onclick={() => onBackfill(streamId, gap.skippedFrom)}
        >
          Load Backfill
        </button>
      {/if}
    </div>
  {/if}

  <div
    bind:this={viewportEl}
    class="ls-viewport"
    role="log"
    aria-live="off"
    aria-label={`${title} output`}
  >
    {#each filteredLines as line (line.seq)}
      <div class="ls-line" data-level={(line.level || 'INFO').toUpperCase()}>
        <span class="ls-seq">#{line.seq}</span>
        <span class="ls-lvl">{(line.level || 'INFO').toUpperCase()}</span>
        {#if line.taskId}
          <span class="ls-task">{line.taskId}</span>
        {/if}
        <span class="ls-msg">{line.message}</span>
      </div>
    {:else}
      <div class="ls-empty">{emptyMessage}</div>
    {/each}
  </div>
</section>

<style>
  .ls-wrap {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
    padding: var(--sp-2h);
    min-inline-size: 0;
  }

  .ls-head {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
  }

  .ls-title-group,
  .ls-controls {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sp-1h);
  }

  .ls-title {
    font-size: var(--text-xs);
    font-weight: 600;
  }

  .ls-id,
  .ls-count {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .ls-field {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1);
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .ls-select,
  .ls-input,
  .ls-btn {
    min-block-size: 26px;
    padding: 2px var(--sp-2);
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    background: var(--bg);
    color: var(--text);
    font-size: var(--text-2xs);
  }

  .ls-btn {
    cursor: pointer;
    background: var(--surface);
  }

  .ls-btn[aria-pressed='true'] {
    background: var(--accent-surface);
    border-color: var(--accent-border);
    color: var(--accent);
  }

  .ls-gap {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-1h) var(--sp-2h);
    border-radius: var(--r-sm);
    border: 1px solid var(--warn);
    background: var(--warning-surface);
    color: var(--text);
    font-size: var(--text-xs);
  }

  .ls-viewport {
    max-block-size: 16rem;
    overflow-y: auto;
    scrollbar-gutter: stable;
    overscroll-behavior: contain;
    padding: var(--sp-2);
    border-radius: var(--r-sm);
    background: var(--code-bg);
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .ls-line {
    display: flex;
    gap: var(--sp-2);
    align-items: baseline;
    line-height: 1.45;
  }

  .ls-seq,
  .ls-task {
    color: var(--text-muted);
    flex-shrink: 0;
  }

  .ls-lvl {
    font-weight: 600;
    min-inline-size: 3rem;
    flex-shrink: 0;
  }

  .ls-line[data-level='WARN'] .ls-lvl {
    color: var(--warn);
  }

  .ls-line[data-level='ERROR'] .ls-lvl {
    color: var(--err);
  }

  .ls-msg {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }

  .ls-empty {
    padding: var(--sp-3);
    text-align: center;
    color: var(--text-muted);
  }
</style>
