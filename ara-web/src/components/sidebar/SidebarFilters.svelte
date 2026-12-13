<script lang="ts">
  import Icon from '../Icon.svelte';
  import { railState } from '../../lib/sidebarRail.svelte';
  import { SCRATCH_PROJECT_ID } from '../../lib/state.svelte';
  import { makeMonogram } from '../../lib/format';
  import type { SidebarLayout } from '../../lib/threadLifecycle';
  import type { ProjectInfo } from '../../lib/types';

  let {
    idPrefix, layout, multiProject, hubEnabled, scopeProject, scopeProjectId,
    orderedProjectIds, projectsById, onRemoveProject, onSearch, onQuickWork, showArchived, onToggleShowArchived,
  }: {
    idPrefix: string;
    layout: SidebarLayout;
    multiProject: boolean;
    hubEnabled: boolean;
    scopeProject: ProjectInfo | null;
    scopeProjectId: string | null;
    orderedProjectIds: string[];
    projectsById: Map<string, ProjectInfo>;
    onRemoveProject: (projectId: string) => void;
    onSearch: (query: string) => void;
    onQuickWork: () => void;
    showArchived: boolean;
    onToggleShowArchived: () => void;
  } = $props();
  let searchInputEl: HTMLInputElement | undefined = $state();

  function clearSearch() {
    railState.searchQuery = '';
    onSearch('');
    searchInputEl?.focus();
  }
</script>

{#if hubEnabled || (layout === 'inbox' && multiProject)}
  <div
    class="sidebar-quick-strip"
    data-split={hubEnabled && layout === 'inbox' && multiProject ? 'true' : undefined}
  >
    {#if hubEnabled}
      <button
        type="button"
        class="quick-work-btn"
        onclick={onQuickWork}
        title="Start a new chat"
      >
        <Icon name="sparkles" size={13} />
        <span>New chat</span>
        <span class="quick-work-sub">Chats</span>
      </button>
    {/if}

    {#if layout === 'inbox' && multiProject}
      <div class="scope-bar">
        <label for="{idPrefix}-project-scope" class="visually-hidden">Show threads from</label>
        <span class="scope-field">
          {#if scopeProject}
            <span
              class="project-monogram row-monogram"
              data-slot="project-monogram"
              data-color={scopeProject.color}
              aria-hidden="true"
            >
              {scopeProject.is_scratch || scopeProject.id === SCRATCH_PROJECT_ID
                ? '✦'
                : makeMonogram(scopeProject.name)}
            </span>
          {:else}
            <span class="scope-icon" aria-hidden="true"><Icon name="layers" size={13} /></span>
          {/if}
          <select
            id="{idPrefix}-project-scope"
            class="scope-select"
            value={scopeProjectId ?? ''}
            onchange={(e) => {
              railState.scopeProjectId = e.currentTarget.value || null;
              onSearch(railState.searchQuery);
            }}
          >
            <option value="">All projects</option>
            {#each orderedProjectIds as pid (pid)}
              <option value={pid}>{projectsById.get(pid)?.name ?? pid}</option>
            {/each}
          </select>
          <span class="scope-chevron" aria-hidden="true"><Icon name="chevrons-up-down" size={12} /></span>
        </span>
        {#if scopeProject && hubEnabled && !scopeProject.is_primary && !scopeProject.is_scratch && scopeProject.id !== SCRATCH_PROJECT_ID}
          <button
            type="button"
            class="icon-btn"
            onclick={() => onRemoveProject(scopeProject.id)}
            aria-label="Remove {scopeProject.name} from sidebar"
            title="Remove project from sidebar"
          >
            <Icon name="x" size={13} />
          </button>
        {/if}
      </div>
    {/if}
  </div>
{/if}

<search class="sidebar-search">
  <form
    class="search-wrap"
    onsubmit={(e) => {
      e.preventDefault();
      onSearch(railState.searchQuery);
    }}
  >
    <div class="search-field">
      <label for="{idPrefix}-session-search" class="visually-hidden">Filter threads</label>
      <span class="search-icon" aria-hidden="true">
        <Icon name="search" size={13} />
      </span>
      <input
        bind:this={searchInputEl}
        id="{idPrefix}-session-search"
        type="text"
        role="searchbox"
        inputmode="search"
        enterkeyhint="search"
        autocomplete="off"
        spellcheck={false}
        class="search-input"
        bind:value={railState.searchQuery}
        oninput={(e) => onSearch(e.currentTarget.value)}
        placeholder="Filter threads…"
      />
      {#if railState.searchQuery.length > 0}
        <button
          type="button"
          class="icon-btn search-clear-btn"
          onclick={clearSearch}
          aria-label="Clear filter"
          title="Clear filter"
        >
          <Icon name="circle-x" size={13} />
        </button>
      {/if}
    </div>
    <button
      type="button"
      class="archive-filter-btn"
      data-active={showArchived}
      onclick={onToggleShowArchived}
      title={showArchived ? 'Hide archived threads' : 'Show archived threads'}
      aria-label={showArchived ? 'Hide archived threads' : 'Show archived threads'}
      aria-pressed={showArchived}
    >
      <Icon name="archive" size={12} />
    </button>
  </form>
</search>

<style>
  .sidebar-quick-strip {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    padding: 0 var(--sp-2) var(--sp-1h);
    flex-shrink: 0;
  }

  .quick-work-btn {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    flex: 1;
    min-inline-size: 0;
    min-block-size: max(1.85rem, var(--target-size));
    padding-inline: var(--sp-2h);
    box-sizing: border-box;
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    font-weight: 500;
    white-space: nowrap;
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out);
  }

  .sidebar-quick-strip[data-split='true'] .quick-work-btn {
    flex: 0 0 auto;
    padding-inline: var(--sp-2);
  }

  .sidebar-quick-strip[data-split='true'] .quick-work-sub {
    display: none;
  }

  @media (hover: hover) {
    .quick-work-btn:hover {
      background: var(--wash-hover);
      border-color: var(--border);
    }
  }

  .quick-work-btn:active {
    background: var(--wash-press);
    border-color: var(--border);
  }

  .quick-work-sub {
    margin-inline-start: auto;
    font-size: var(--text-2xs);
    color: var(--text-muted);
    font-weight: 400;
    flex-shrink: 0;
  }

  .sidebar-search {
    padding: 0 var(--sp-2) var(--sp-1h);
    flex-shrink: 0;
  }

  .search-wrap {
    display: flex;
    align-items: center;
    gap: var(--sp-1);
  }

  .search-field {
    position: relative;
    flex: 1;
    min-inline-size: 0;
    display: flex;
    align-items: center;
  }

  .search-icon {
    position: absolute;
    inset-inline-start: var(--sp-2);
    color: var(--icon-muted);
    pointer-events: none;
    display: grid;
    place-items: center;
  }

  .search-input {
    inline-size: 100%;
    min-inline-size: 0;
    block-size: var(--h-control-sm);
    padding-inline: 1.75rem 2.25rem;
    border-radius: var(--r-md);
    border: 1px solid transparent;
    background: var(--wash-hover);
    color: var(--text);
    font-size: var(--text-xs);
    outline: none;
  }
  .search-input::-webkit-search-cancel-button {
    -webkit-appearance: none;
    appearance: none;
  }

  .search-clear-btn {
    position: absolute;
    inset-inline-end: 0;
  }

  .search-input:focus {
    background: var(--surface);
    border-color: var(--ring);
  }

  .archive-filter-btn {
    display: grid;
    place-items: center;
    min-inline-size: max(var(--h-control-sm), var(--target-size));
    min-block-size: max(var(--h-control-sm), var(--target-size));
    inline-size: max(var(--h-control-sm), var(--target-size));
    block-size: max(var(--h-control-sm), var(--target-size));
    border-radius: var(--r-md);
    border: 1px solid transparent;
    background: transparent;
    color: var(--icon-muted);
    cursor: pointer;
    flex-shrink: 0;
  }

  .archive-filter-btn[data-active='true'] {
    background: var(--wash-hover);
    color: var(--accent-text);
  }

  @media (hover: hover) {
    .archive-filter-btn:hover {
      background: var(--wash-hover);
      color: var(--accent-text);
    }
  }

  .archive-filter-btn:active {
    background: var(--wash-press);
    color: var(--accent-text);
  }

  .scope-bar {
    display: flex;
    align-items: center;
    gap: var(--sp-1);
    flex: 1;
    min-inline-size: 0;
  }

  .scope-field {
    position: relative;
    flex: 1;
    min-inline-size: 0;
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    min-block-size: max(1.85rem, var(--target-size));
    padding-inline: var(--sp-2);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface);
    color: var(--text-muted);
  }

  @media (hover: hover) {
    .scope-field:hover {
      background: var(--sidebar-row-hover);
      color: var(--text);
    }
  }

  .scope-field:has(.scope-select:focus-visible) {
    outline: 2px solid var(--ring);
    outline-offset: -2px;
  }

  .scope-icon,
  .scope-chevron {
    display: inline-grid;
    place-items: center;
    flex-shrink: 0;
    color: var(--icon-muted);
  }

  .scope-chevron {
    margin-inline-start: auto;
  }
  .scope-select {
    appearance: none;
    position: absolute;
    inset: 0;
    inline-size: 100%;
    padding-inline: calc(var(--sp-2) + 1.05rem + var(--sp-1h)) 1.5rem;
    border: 0;
    background: transparent;
    color: inherit;
    font: inherit;
    font-size: var(--text-xs);
    font-weight: 500;
    text-overflow: ellipsis;
    cursor: pointer;
    outline: none;
  }

  @media (pointer: coarse) {
    .scope-select {
      font-size: var(--text-sm);
    }
  }

  :global(:root:is([data-keyboard-open='true'], [data-vv-pinned='true'])) :global(.sidebar-panel[data-drawer-mode='mobile']) .sidebar-search {
    position: sticky;
    inset-block-start: 0;
    z-index: 2;
    background: var(--sidebar);
  }
</style>
