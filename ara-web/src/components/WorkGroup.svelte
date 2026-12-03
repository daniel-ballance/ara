<script lang="ts">
  import { tick } from 'svelte';
  import { formatDuration, type WorkGroupRow } from '../lib/timeline';
  import Icon from './Icon.svelte';
  import ToolBlock from './ToolBlock.svelte';

  interface Props {
    group: WorkGroupRow;
    forcedOpen?: boolean | null;
    onToggleOverride?: (groupId: string, open: boolean) => void;
    onCopied?: (msg: string) => void;
  }

  let { group, forcedOpen = null, onToggleOverride, onCopied }: Props = $props();

  let containerEl: HTMLDivElement | undefined = $state();
  let showEditMenu = $state(false);

  const isOpen = $derived(forcedOpen !== null ? forcedOpen : group.hasError);
  const durationLabel = $derived(formatDuration(group.durationMs));
  const headingText = $derived(
    group.isActive && group.liveText ? group.liveText : group.summaryText,
  );

  function handleToggle(event: Event) {
    const el = event.currentTarget as HTMLDetailsElement;
    onToggleOverride?.(group.id, el.open);
    if (!el.open) showEditMenu = false;
  }

  async function jumpToEdit(stepId: string) {
    showEditMenu = false;
    onToggleOverride?.(group.id, true);
    await tick();
    const target = containerEl?.querySelector(`[data-step-id="${CSS.escape(stepId)}"]`);
    if (target instanceof HTMLDetailsElement) {
      target.open = true;
      target.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    }
  }
</script>

<div class="work-cluster" data-timeline-row-kind="work" bind:this={containerEl}>
  {#if group.singleTool}
    <!-- Single-tool turn: render directly as one specific disclosure (no nested group box). -->
    <ToolBlock
      id={group.singleTool.id}
      name={group.singleTool.name}
      argsRaw={group.singleTool.argsRaw}
      argsComplete={group.singleTool.argsComplete}
      result={group.singleTool.result}
      status={group.singleTool.status}
      startedAtMs={group.singleTool.startedAtMs}
      endedAtMs={group.singleTool.endedAtMs}
      defaultOpen={forcedOpen === true || group.singleTool.status === 'error'}
      {onCopied}
    />
  {:else}
    <div class="work-header-wrap">
      <details class="work-details" open={isOpen} ontoggle={handleToggle}>
        <summary class="work-summary" data-active={group.isActive} data-error={group.hasError}>
          <span class="work-glyph" data-active={group.isActive} data-error={group.hasError}>
            {#if group.isActive}
              <Icon name="loader-circle" size={14} class="spin" />
            {:else if group.hasError}
              <Icon name="circle-x" size={14} />
            {:else if group.toolCount === 0 && group.reasoningCount > 0}
              <Icon name="brain" size={14} />
            {:else}
              <Icon name="terminal" size={14} />
            {/if}
          </span>

          <span class="work-summary-text" class:shimmer={group.isActive}>
            {headingText}
          </span>

          <span class="work-meta">
            {#if group.diffAdded > 0 || group.diffRemoved > 0}
              <span class="diff-mini">
                {#if group.diffAdded > 0}<span class="diff-stat-add">+{group.diffAdded}</span>{/if}
                {#if group.diffRemoved > 0}<span class="diff-stat-del">−{group.diffRemoved}</span>{/if}
              </span>
            {/if}
            {#if durationLabel}
              <span class="work-dur">{durationLabel}</span>
            {/if}
            <span class="work-chev" aria-hidden="true">
              <Icon name="chevron-right" size={12} />
            </span>
          </span>
        </summary>

        <div class="work-rail">
          {#each group.steps as step (step.id)}
            {#if step.kind === 'tool'}
              <ToolBlock
                id={step.id}
                name={step.name}
                argsRaw={step.argsRaw}
                argsComplete={step.argsComplete}
                result={step.result}
                status={step.status}
                startedAtMs={step.startedAtMs}
                endedAtMs={step.endedAtMs}
                defaultOpen={step.status === 'error'}
                {onCopied}
              />
            {:else if step.kind === 'reasoning'}
              {@const rDur =
                step.startedAtMs && step.endedAtMs && step.endedAtMs >= step.startedAtMs
                  ? formatDuration(step.endedAtMs - step.startedAtMs)
                  : null}
              <details class="reason-step" open={!step.done}>
                <summary class="reason-summary">
                  <Icon name="brain" size={14} />
                  <span class:shimmer={!step.done}>
                    {step.done ? (rDur ? `Thought for ${rDur}` : 'Thought process') : 'Thinking…'}
                  </span>
                  <span class="reason-chev" aria-hidden="true">
                    <Icon name="chevron-right" size={12} />
                  </span>
                </summary>
                {#if step.text.trim()}
                  <div class="reason-body">{step.text}</div>
                {/if}
              </details>
            {:else if step.kind === 'notice'}
              <div class="work-notice">
                <Icon name="info" size={13} />
                <span>{step.text}</span>
              </div>
            {/if}
          {/each}
        </div>
      </details>

      <!-- Sibling turn-local edit index button (kept outside <summary> for clean a11y). -->
      {#if !isOpen && group.edits.length > 0}
        <div class="edit-jump-wrap">
          {#if group.edits.length === 1}
            <button
              type="button"
              class="btn btn-ghost btn-sm edit-jump-btn"
              onclick={() => void jumpToEdit(group.edits[0].stepId)}
            >
              <Icon name="file-diff" size={13} />
              <span>View edit</span>
            </button>
          {:else}
            <button
              type="button"
              class="btn btn-ghost btn-sm edit-jump-btn"
              aria-expanded={showEditMenu}
              onclick={() => {
                showEditMenu = !showEditMenu;
              }}
            >
              <Icon name="file-diff" size={13} />
              <span>View edits ({group.edits.length})</span>
            </button>
          {/if}
        </div>
      {/if}
    </div>

    {#if showEditMenu && group.edits.length > 1}
      <div class="edit-index" role="region" aria-label="Edits in this turn">
        {#each group.edits as ed}
          <button
            type="button"
            class="edit-index-row"
            onclick={() => void jumpToEdit(ed.stepId)}
          >
            <Icon name="file-pen-line" size={13} />
            <span class="edit-index-path">{ed.path}</span>
            <span class="diff-mini">
              {#if ed.added > 0}<span class="diff-stat-add">+{ed.added}</span>{/if}
              {#if ed.removed > 0}<span class="diff-stat-del">−{ed.removed}</span>{/if}
            </span>
          </button>
        {/each}
      </div>
    {/if}
  {/if}

  {#if !group.isActive && group.edits.length > 0 && !showEditMenu}
    <div class="changed-files-strip" role="region" aria-label="Files edited in this turn">
      <span class="changed-files-label">
        <Icon name="file-diff" size={12} />
        <span>{group.edits.length === 1 ? '1 file edited' : `${group.edits.length} files edited`}</span>
      </span>
      <div class="changed-files-chips">
        {#each group.edits as ed, idx (`${ed.stepId}:${idx}`)}
          <button
            type="button"
            class="changed-file-chip"
            title="Inspect diff for {ed.path}"
            onclick={() => void jumpToEdit(ed.stepId)}
          >
            <span class="changed-file-name">{ed.path.split('/').pop() || ed.path}</span>
            {#if ed.added > 0}<span class="diff-stat-add">+{ed.added}</span>{/if}
            {#if ed.removed > 0}<span class="diff-stat-del">−{ed.removed}</span>{/if}
          </button>
        {/each}
      </div>
    </div>
  {/if}
</div>

<style>
  .work-cluster {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .work-header-wrap {
    display: flex;
    align-items: flex-start;
    gap: var(--sp-1);
  }

  .work-details {
    flex: 1;
    min-inline-size: 0;
  }

  .work-summary {
    display: grid;
    grid-template-columns: var(--icon-sm) minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--sp-2);
    min-block-size: max(1.85rem, var(--target-size));
    padding-inline: var(--sp-2);
    margin-inline: calc(-1 * var(--sp-2));
    border-radius: var(--r-sm);
    color: var(--text-muted);
    font-size: var(--text-sm);
    cursor: pointer;
    list-style: none;
    user-select: none;
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .work-summary::-webkit-details-marker {
    display: none;
  }

  .work-summary:hover {
    background: var(--wash-hover);
    color: var(--text);
  }

  .work-summary[data-error='true'] {
    color: var(--err-text);
  }

  .work-glyph {
    display: grid;
    place-items: center;
    color: var(--icon-muted);
  }

  .work-glyph[data-active='true'] {
    color: var(--accent);
  }

  .work-glyph[data-error='true'] {
    color: var(--err-text);
  }

  .work-summary-text {
    font-weight: 500;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .work-meta {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    flex-shrink: 0;
  }

  .diff-mini {
    display: inline-flex;
    gap: 4px;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    font-weight: 500;
  }

  .work-dur {
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .work-chev {
    display: grid;
    place-items: center;
    color: var(--icon-muted);
    opacity: 0.7;
    transition:
      rotate var(--dur-2) var(--ease-out),
      opacity var(--dur-1) var(--ease-out);
  }

  .work-details[open] > .work-summary .work-chev {
    rotate: 90deg;
    opacity: 1;
  }

  .work-rail {
    margin-inline-start: 6px;
    padding-inline-start: var(--sp-3);
    padding-block: var(--sp-1) var(--sp-1);
    border-inline-start: 1px solid var(--border-faint);
    display: flex;
    flex-direction: column;
    gap: 2px;
  }

  .reason-summary {
    display: grid;
    grid-template-columns: var(--icon-sm) minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--sp-2);
    min-block-size: max(1.75rem, var(--target-size));
    padding-inline: var(--sp-2);
    margin-inline: calc(-1 * var(--sp-2));
    border-radius: var(--r-sm);
    font-size: var(--text-sm);
    color: var(--text-muted);
    cursor: pointer;
    list-style: none;
  }

  .reason-summary::-webkit-details-marker {
    display: none;
  }

  .reason-summary:hover {
    background: var(--wash-hover);
    color: var(--text);
  }

  .reason-chev {
    display: grid;
    place-items: center;
    opacity: 0;
    transition:
      rotate var(--dur-2) var(--ease-out),
      opacity var(--dur-1) var(--ease-out);
  }

  .reason-summary:is(:hover, :focus-visible) .reason-chev,
  .reason-step[open] > .reason-summary .reason-chev {
    opacity: 1;
  }

  .reason-step[open] > .reason-summary .reason-chev {
    rotate: 90deg;
  }

  .reason-body {
    padding: var(--sp-1) 0 var(--sp-2) calc(var(--icon-sm) + var(--sp-2));
    font-size: var(--text-sm);
    line-height: 1.5;
    color: var(--text-muted);
    white-space: pre-wrap;
    max-block-size: 16rem;
    overflow-y: auto;
  }

  .work-notice {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    padding-block: var(--sp-1);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .edit-jump-wrap {
    flex-shrink: 0;
  }

  .edit-jump-btn {
    color: var(--accent-text);
  }

  .edit-index {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: var(--sp-1);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface);
  }

  .edit-index-row {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-block-size: var(--h-control-sm);
    padding-inline: var(--sp-2);
    border: 0;
    border-radius: var(--r-sm);
    background: transparent;
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    color: var(--text);
    text-align: start;
    cursor: pointer;
  }

  .edit-index-row:hover {
    background: var(--wash-hover);
  }

  .edit-index-path {
    flex: 1;
    min-inline-size: 0;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .changed-files-strip {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--sp-1h);
    padding-block: 2px;
  }

  .changed-files-label {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: var(--text-2xs);
    color: var(--text-muted);
    margin-inline-end: 2px;
  }

  .changed-files-chips {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-1);
    min-inline-size: 0;
  }

  .changed-file-chip {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    max-inline-size: 16rem;
    min-block-size: 1.55rem;
    padding: 0 var(--sp-2);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-full);
    background: var(--surface);
    color: var(--text);
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out);
  }

  .changed-file-chip:hover {
    background: var(--wash-hover);
    border-color: var(--border);
  }

  .changed-file-name {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }
</style>
