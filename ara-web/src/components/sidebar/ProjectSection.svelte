<script lang="ts">
  import Icon from '../Icon.svelte';
  import type { Snippet } from 'svelte';
  import type { SidebarRow } from '../../lib/threadLifecycle';
  import { makeMonogram } from '../../lib/timelineRows';
  import type { ProjectInfo } from '../../lib/types';

  interface Props {
    proj: ProjectInfo;
    isScratch: boolean;
    isActiveProject: boolean;
    collapsed: boolean;
    threads: SidebarRow[];
    badge: { attention: number; running: number };
    hubEnabled: boolean;
    emptyText: string;
    onToggleProject: (projectId: string) => void;
    onNewThreadInProject: (projectId: string) => void;
    onRemoveProject: (projectId: string) => void;
    renderRow: Snippet<[SidebarRow, 'folder' | 'card' | 'slim']>;
  }

  let {
    proj, isScratch, isActiveProject, collapsed, threads, badge, hubEnabled, emptyText,
    onToggleProject, onNewThreadInProject, onRemoveProject, renderRow,
  }: Props = $props();
</script>

<section class="project-section" data-scratch={isScratch} data-active-project={isActiveProject}>
  <div class="project-row">
    <button
      type="button"
      class="project-toggle"
      aria-expanded={!collapsed}
      onclick={() => onToggleProject(proj.id)}
    >
      <Icon name={collapsed ? 'chevron-right' : 'chevron-down'} size={12} />
      <span class="project-monogram" data-slot="project-monogram" data-color={proj.color} aria-hidden="true">
        {#if isScratch}✦{:else if proj.mode === 'chat'}<Icon name="message-circle-question" size={12} />{:else}{makeMonogram(proj.name)}{/if}
      </span>
      <span class="project-title">{proj.name}</span>
      {#if !isScratch && proj.mode !== 'chat' && proj.git_branch}
        <span class="project-branch" title={proj.git_branch}>{proj.git_branch}</span>
      {/if}
      {#if badge.attention > 0}
        <span class="proj-badge attention" title="{badge.attention} needing attention">
          {badge.attention}
        </span>
      {:else if badge.running > 0}
        <span class="proj-badge running" title="{badge.running} working">
          {badge.running}
        </span>
      {/if}
    </button>

    <div class="project-actions">
      <button
        type="button"
        class="icon-btn xs"
        onclick={() => onNewThreadInProject(proj.id)}
        aria-label="New thread in {proj.name}"
        title="New thread in {proj.name}"
      >
        <Icon name="plus" size={13} />
      </button>
      {#if hubEnabled && !isScratch && !proj.is_primary}
        <button
          type="button"
          class="icon-btn xs proj-remove"
          onclick={() => onRemoveProject(proj.id)}
          aria-label="Remove {proj.name} from sidebar"
          title="Remove from sidebar"
        >
          <Icon name="x" size={12} />
        </button>
      {/if}
    </div>
  </div>

  {#if !collapsed}
    {#if threads.length === 0}
      <p class="empty-note">
        {emptyText}
      </p>
    {:else}
      <ul class="thread-ul">
        {#each threads as row (row.key)}
          {@render renderRow(row, 'folder')}
        {/each}
      </ul>
    {/if}
  {/if}
</section>

<style>

  .project-section {
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .project-row {
    display: flex;
    align-items: center;
    gap: 2px;
    min-block-size: 1.85rem;
    padding-inline: var(--sp-1);
    border-radius: var(--r-md);
    transition: background-color var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .project-row:hover {
      background: var(--wash-hover);
    }
  }

  .project-row:has(.project-toggle:active) {
    background: var(--wash-press);
  }

  .project-toggle {
    all: unset;
    flex: 1;
    min-inline-size: 0;
    min-block-size: var(--target-size);
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    cursor: pointer;
    color: var(--text-muted);
    padding-block: 0.25rem;
    border-radius: var(--r-sm);
  }

  .project-toggle:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .project-section[data-active-project='true'] .project-title {
    color: var(--text);
    font-weight: 600;
  }

  .project-title {
    font-size: var(--text-xs);
    font-weight: 500;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .project-branch {
    font-family: var(--font-mono);
    font-size: 0.65rem;
    color: var(--text-muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    max-inline-size: 5.5rem;
  }

  .proj-badge {
    font-family: var(--font-mono);
    font-size: 0.65rem;
    font-weight: 600;
    padding: 0 0.35rem;
    border-radius: var(--r-full);
    flex-shrink: 0;
  }

  .proj-badge.attention {
    background: var(--warning-surface);
    color: var(--warn-text);
  }

  .proj-badge.running {
    background: var(--accent-surface);
    color: var(--accent-text);
  }

  .project-actions {
    display: flex;
    align-items: center;
    gap: 1px;
    flex-shrink: 0;
  }

  @media (hover: hover) and (pointer: fine) {
    .proj-remove { opacity: 0; }
    .project-row:hover .proj-remove,
    .proj-remove:focus-visible { opacity: 1; }
  }
</style>
