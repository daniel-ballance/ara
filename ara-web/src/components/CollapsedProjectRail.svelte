<script lang="ts">
  import { SCRATCH_PROJECT_ID, store } from '../lib/state.svelte';
  import { makeMonogram } from '../lib/format';
  import { resetToBlankThread } from '../lib/stores/threadRegistry.svelte';
  import Icon from './Icon.svelte';

  let { focusComposer, openAddProject }: { focusComposer: () => void; openAddProject: () => void } = $props();
</script>

{#if store.sidebarCollapsed && store.projects.length > 1}
  <nav class="collapsed-project-rail desktop-only" aria-label="Projects">
    <button
      type="button"
      class="rail-pill"
      onclick={() => {
        void store.startQuickWork();
        focusComposer();
      }}
      title="New chat"
      aria-label="New chat"
    >
      <Icon name="sparkles" size={14} />
    </button>
    <span class="rail-divider" aria-hidden="true"></span>
    {#each store.projects.filter((p) => !p.is_scratch && p.id !== SCRATCH_PROJECT_ID) as proj (proj.id)}
      {@const active = proj.id === store.activeProjectId}
      <button
        type="button"
        class="rail-pill"
        data-active={active}
        onclick={() => {
          if (active) return;
          const latest = (store.projectSessions[proj.id] ?? [])
            .filter(s => !s.archived).sort((a, b) => b.updated_at.localeCompare(a.updated_at))[0];
          if (latest) void store.openSession(latest.session_id, proj.id);
          else {
            resetToBlankThread(store, proj.id);
            void store.connectProject(proj.id, { wake: true });
          }
        }}
        title={proj.name}
        aria-label="{makeMonogram(proj.name)} Switch to {proj.name}"
      >
        <span>{makeMonogram(proj.name)}</span>
      </button>
    {/each}
    {#if store.hubEnabled}
      <button
        type="button"
        class="rail-pill muted"
        onclick={() => {
          openAddProject();
        }}
        title="Add project"
        aria-label="Add project workspace"
      >
        <Icon name="plus" size={14} />
      </button>
    {/if}
  </nav>
{/if}

<style>
  .collapsed-project-rail {
    display: none;
  }

  @media (min-width: 60rem) {
    .collapsed-project-rail {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: var(--sp-1h);
      padding-block: var(--sp-2h);
      background: var(--sidebar);
      border-inline-end: 1px solid var(--border-faint);
    }
  }

  @media (min-width: 56rem) and (max-width: 59.999rem) {
    :global(.app-shell[data-stage-open='false']) .collapsed-project-rail {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: var(--sp-1h);
      padding-block: var(--sp-2h);
      background: var(--sidebar);
      border-inline-end: 1px solid var(--border-faint);
    }
  }

  .rail-pill {
    inline-size: 2rem;
    block-size: 2rem;
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: var(--surface);
    color: var(--text-muted);
    font-size: 0.7rem;
    font-weight: 600;
    display: grid;
    place-items: center;
    cursor: pointer;
  }

  .rail-pill[data-active='true'] {
    background: var(--accent-surface);
    border-color: var(--accent-border);
    color: var(--accent-text);
  }

  @media (hover: hover) {
    .rail-pill:hover {
      background: var(--accent-surface);
      border-color: var(--accent-border);
      color: var(--accent-text);
    }
  }

  .rail-pill:active {
    background: var(--wash-press);
    border-color: var(--border-strong);
    color: var(--text);
  }

  .rail-pill.muted {
    background: transparent;
    border-style: dashed;
  }

  .rail-divider {
    inline-size: 1.25rem;
    block-size: 1px;
    background: var(--border-faint);
    margin-block: 2px;
  }
</style>
