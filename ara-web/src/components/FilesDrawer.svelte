<script lang="ts">
  import type { EditIndexEntry } from '../lib/timeline';
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    overlay?: boolean;
    edits: EditIndexEntry[];
    branch: string | null;
    worktreePath: string | null;
    onClose: () => void;
    onSelectStep: (stepId: string) => void;
  }

  let { open, overlay = false, edits, branch, worktreePath, onClose, onSelectStep }: Props = $props();

  interface AggregatedFile {
    path: string;
    added: number;
    removed: number;
    count: number;
    latestStepId: string;
    proposed: boolean;
  }

  const files = $derived.by((): AggregatedFile[] => {
    const map = new Map<string, AggregatedFile>();
    for (const e of edits) {
      const prev = map.get(e.path);
      if (prev) {
        prev.added += e.added;
        prev.removed += e.removed;
        prev.count += 1;
        prev.latestStepId = e.stepId;
        prev.proposed = prev.proposed && e.proposed;
      } else {
        map.set(e.path, {
          path: e.path,
          added: e.added,
          removed: e.removed,
          count: 1,
          latestStepId: e.stepId,
          proposed: e.proposed,
        });
      }
    }
    return Array.from(map.values());
  });

  const totals = $derived.by(() => {
    let added = 0;
    let removed = 0;
    for (const f of files) {
      added += f.added;
      removed += f.removed;
    }
    return { added, removed };
  });
</script>

{#if open}
  <aside class="files-drawer" class:overlay aria-label="Changed files in thread">
    <header class="drawer-head">
      <div class="drawer-title">
        <Icon name="file-diff" size={14} />
        <span>Changed files</span>
        <span class="drawer-count">{files.length}</span>
      </div>
      <button
        type="button"
        class="icon-btn"
        onclick={onClose}
        aria-label="Close changed files drawer"
      >
        <Icon name="x" size={14} />
      </button>
    </header>

    {#if branch || worktreePath}
      <div class="drawer-meta">
        {#if branch}
          <span class="meta-pill">
            <Icon name="git-branch" size={11} />
            <span>{branch}</span>
          </span>
        {/if}
        {#if worktreePath}
          <span class="meta-pill" title={worktreePath}>worktree</span>
        {/if}
      </div>
    {/if}

    {#if files.length === 0}
      <p class="drawer-empty">No file edits recorded in this thread yet.</p>
    {:else}
      <div class="drawer-summary">
        <span>{files.length} {files.length === 1 ? 'file' : 'files'}</span>
        <span class="diff-stats">
          {#if totals.added > 0}<span class="stat-add">+{totals.added}</span>{/if}
          {#if totals.removed > 0}<span class="stat-del">-{totals.removed}</span>{/if}
        </span>
      </div>
      <ul class="file-list">
        {#each files as f (f.path)}
          <li>
            <button
              type="button"
              class="file-row"
              onclick={() => onSelectStep(f.latestStepId)}
              title="Jump to latest edit of {f.path}"
            >
              <Icon name="file-pen-line" size={13} />
              <span class="file-path">{f.path}</span>
              <span class="diff-stats">
                {#if f.added > 0}<span class="stat-add">+{f.added}</span>{/if}
                {#if f.removed > 0}<span class="stat-del">-{f.removed}</span>{/if}
              </span>
            </button>
          </li>
        {/each}
      </ul>
    {/if}
  </aside>
{/if}

<style>
  .files-drawer {
    display: flex;
    flex-direction: column;
    inline-size: 18.5rem;
    flex-shrink: 0;
    border-inline-start: 1px solid var(--border-faint);
    background: var(--sidebar-bg, var(--surface));
    min-block-size: 0;
    overflow: hidden;
  }

  .files-drawer.overlay {
    position: fixed;
    inset-block: 0;
    inset-inline-end: 0;
    inline-size: min(21rem, 92vw);
    z-index: 40;
    box-shadow: var(--shadow-lg, -8px 0 28px rgba(0, 0, 0, 0.35));
  }

  @media (max-width: 72rem) {
    .files-drawer {
      position: fixed;
      inset-block: 0;
      inset-inline-end: 0;
      inline-size: min(21rem, 92vw);
      z-index: 40;
      box-shadow: var(--shadow-lg, -8px 0 28px rgba(0, 0, 0, 0.35));
    }
  }

  .drawer-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    min-block-size: var(--h-topbar);
    padding-inline: var(--sp-3) var(--sp-2);
    border-bottom: 1px solid var(--border-faint);
  }

  .drawer-title {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text);
  }

  .drawer-count {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    padding: 0 0.4rem;
    border-radius: var(--r-full);
    background: var(--wash-hover);
    color: var(--text-muted);
  }

  .drawer-meta {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1);
    padding: var(--sp-2) var(--sp-3) 0;
  }

  .meta-pill {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    padding: 0.1rem 0.45rem;
    border-radius: var(--r-full);
    background: var(--wash-hover);
    color: var(--text-muted);
  }

  .drawer-summary {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: var(--sp-2) var(--sp-3);
    font-size: var(--text-2xs);
    color: var(--text-muted);
    border-bottom: 1px solid var(--border-faint);
  }

  .drawer-empty {
    margin: 0;
    padding: var(--sp-4) var(--sp-3);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .file-list {
    list-style: none;
    margin: 0;
    padding: var(--sp-2);
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .file-row {
    all: unset;
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    inline-size: 100%;
    box-sizing: border-box;
    padding: 0.4rem var(--sp-2);
    border-radius: var(--r-sm);
    font-size: var(--text-xs);
    color: var(--text);
    cursor: pointer;
  }

  .file-row:hover {
    background: var(--wash-hover);
  }

  .file-path {
    flex: 1;
    min-inline-size: 0;
    font-family: var(--font-mono);
    font-size: 0.72rem;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .diff-stats {
    display: inline-flex;
    gap: 0.3rem;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    flex-shrink: 0;
  }

  .stat-add {
    color: var(--success, #4ade80);
  }

  .stat-del {
    color: var(--danger, #f87171);
  }
</style>
