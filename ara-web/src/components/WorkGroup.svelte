<script lang="ts">
  import { tick } from 'svelte';
  import { formatDuration, revealEditStep, type WorkGroupRow } from '../lib/timeline';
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

  const editMenuRows = $derived.by(() => {
    const totals = new Map<string, number>();
    for (const ed of group.edits) {
      totals.set(ed.path, (totals.get(ed.path) ?? 0) + 1);
    }
    const seen = new Map<string, number>();
    return group.edits.map((ed) => {
      const n = (seen.get(ed.path) ?? 0) + 1;
      seen.set(ed.path, n);
      const repeated = (totals.get(ed.path) ?? 0) > 1;
      return {
        ...ed,
        ordinal: repeated ? n : null,
      };
    });
  });

  function handleToggle(event: Event) {
    const el = event.currentTarget as HTMLDetailsElement;
    onToggleOverride?.(group.id, el.open);
    if (!el.open) showEditMenu = false;
  }

  async function jumpToEdit(stepId: string) {
    showEditMenu = false;
    onToggleOverride?.(group.id, true);
    await tick();
    revealEditStep(stepId, containerEl ?? document);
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
              title="View edit"
              onclick={() => void jumpToEdit(group.edits[0].stepId)}
            >
              <Icon name="file-diff" size={14} />
              <span class="edit-jump-label">View edit</span>
              <span class="edit-jump-compact-count" aria-hidden="true">1</span>
            </button>
          {:else}
            <button
              type="button"
              class="btn btn-ghost btn-sm edit-jump-btn"
              aria-expanded={showEditMenu}
              title={`View edits (${group.edits.length})`}
              onclick={() => {
                showEditMenu = !showEditMenu;
              }}
            >
              <Icon name="file-diff" size={14} />
              <span class="edit-jump-label">View edits ({group.edits.length})</span>
              <span class="edit-jump-compact-count" aria-hidden="true">{group.edits.length}</span>
            </button>
          {/if}
        </div>
      {/if}
    </div>

    {#if showEditMenu && group.edits.length > 1}
      <div class="edit-index" role="region" aria-label="Edits in this turn">
        {#each editMenuRows as ed, idx (`${ed.stepId}:${idx}`)}
          <button
            type="button"
            class="edit-index-row"
            onclick={() => void jumpToEdit(ed.stepId)}
          >
            <Icon name="file-pen-line" size={13} />
            <span class="edit-index-main">
              <span class="edit-index-path">{ed.path}</span>
              {#if ed.ordinal !== null}
                <span class="edit-index-ordinal">#{ed.ordinal}</span>
              {/if}
              {#if ed.detail}
                <span class="edit-index-detail">{ed.detail}</span>
              {/if}
            </span>
            <span class="diff-mini">
              {#if ed.added > 0}<span class="diff-stat-add">+{ed.added}</span>{/if}
              {#if ed.removed > 0}<span class="diff-stat-del">−{ed.removed}</span>{/if}
            </span>
          </button>
        {/each}
      </div>
    {/if}
  {/if}

  {#if !group.isActive && group.editedFiles.length > 0 && !showEditMenu}
    <div class="changed-files-strip" role="region" aria-label="Files edited in this turn">
      <span class="changed-files-label">
        <Icon name="file-diff" size={12} />
        <span>
          {group.editedFiles.length === 1
            ? '1 file edited'
            : `${group.editedFiles.length} files edited`}
        </span>
      </span>
      <div class="changed-files-chips">
        {#each group.editedFiles as file (file.path)}
          <button
            type="button"
            class="changed-file-chip"
            title="Inspect diff for {file.path}"
            onclick={() => void jumpToEdit(file.latestStepId)}
          >
            <span class="changed-file-name">{file.displayName}</span>
            {#if file.added > 0}<span class="diff-stat-add">+{file.added}</span>{/if}
            {#if file.removed > 0}<span class="diff-stat-del">−{file.removed}</span>{/if}
          </button>
        {/each}
      </div>
    </div>
  {/if}
</div>

<style>
  .work-cluster {
    container: work-cluster / inline-size;
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
    inline-size: 100%;
    min-inline-size: 0;
  }

  .work-header-wrap {
    display: flex;
    align-items: center;
    gap: var(--sp-1);
    inline-size: 100%;
    min-inline-size: 0;
  }

  .work-details {
    flex: 1;
    min-inline-size: 0;
  }

  .work-summary {
    display: grid;
    grid-template-columns: var(--icon-sm) minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--sp-1h);
    inline-size: 100%;
    min-block-size: max(1.85rem, var(--target-size));
    padding-inline: var(--sp-1h);
    margin-inline: 0;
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

  @media (hover: hover) {
    .work-summary:hover {
      background: var(--wash-hover);
      color: var(--text);
    }
  }

  .work-summary:active {
    background: var(--wash-press);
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
    min-inline-size: 0;
    font-weight: 500;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .work-meta {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    flex-shrink: 0;
    white-space: nowrap;
  }

  .diff-mini {
    display: inline-flex;
    gap: 4px;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    font-weight: 500;
    white-space: nowrap;
  }

  .work-dur {
    font-size: var(--text-2xs);
    color: var(--text-muted);
    white-space: nowrap;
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
    margin-inline-start: 12px;
    padding-inline-start: var(--sp-1h);
    padding-inline-end: 0;
    padding-block: var(--sp-1) var(--sp-1);
    border-inline-start: 1px solid var(--border-faint);
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-inline-size: 0;
  }

  .reason-step {
    inline-size: 100%;
    min-inline-size: 0;
  }

  .reason-summary {
    display: grid;
    grid-template-columns: var(--icon-sm) minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--sp-1h);
    inline-size: 100%;
    min-block-size: max(1.75rem, var(--target-size));
    padding-inline: var(--sp-1h);
    margin-inline: 0;
    border-radius: var(--r-sm);
    font-size: var(--text-sm);
    color: var(--text-muted);
    cursor: pointer;
    list-style: none;
  }

  .reason-summary::-webkit-details-marker {
    display: none;
  }

  @media (hover: hover) {
    .reason-summary:hover {
      background: var(--wash-hover);
      color: var(--text);
    }
  }

  .reason-summary:active {
    background: var(--wash-press);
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

  @media (hover: none), (pointer: coarse) {
    .reason-chev {
      opacity: 0.7;
    }
  }

  .reason-summary:is(:hover, :focus-visible) .reason-chev,
  .reason-step[open] > .reason-summary .reason-chev {
    opacity: 1;
  }

  .reason-step[open] > .reason-summary .reason-chev {
    rotate: 90deg;
  }

  .reason-body {
    padding: var(--sp-1) 0 var(--sp-2) var(--sp-2);
    font-size: var(--text-sm);
    line-height: 1.5;
    color: var(--text-muted);
    white-space: pre-wrap;
    max-block-size: 16rem;
    overflow-y: auto;
    min-inline-size: 0;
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
    block-size: auto;
    min-block-size: max(var(--h-control-sm), var(--target-size));
    min-inline-size: var(--target-size);
    padding-inline: var(--sp-1h);
    gap: var(--sp-1);
  }

  /* Narrow: keep the full label for assistive tech, show only icon + count. */
  .edit-jump-label {
    position: absolute;
    inline-size: 1px;
    block-size: 1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
  }

  .edit-jump-compact-count {
    display: inline;
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    font-weight: 600;
  }

  .edit-index {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: var(--sp-1);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface);
    min-inline-size: 0;
  }

  .edit-index-row {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    inline-size: 100%;
    min-inline-size: 0;
    min-block-size: max(var(--h-control-sm), var(--target-size));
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

  @media (hover: hover) {
    .edit-index-row:hover {
      background: var(--wash-hover);
    }
  }

  .edit-index-row:active {
    background: var(--wash-press);
  }

  .edit-index-main {
    flex: 1;
    min-inline-size: 0;
    display: inline-flex;
    align-items: baseline;
    gap: var(--sp-1h);
    overflow: hidden;
  }

  .edit-index-path {
    flex-shrink: 0;
    max-inline-size: 55%;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .edit-index-ordinal {
    flex-shrink: 0;
    font-size: var(--text-2xs);
    color: var(--text-muted);
    padding: 0 0.3rem;
    border-radius: var(--r-xs);
    background: var(--wash-hover);
  }

  .edit-index-detail {
    flex: 1;
    min-inline-size: 0;
    color: var(--text-muted);
    font-size: var(--text-2xs);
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
    padding-inline: var(--sp-1h);
    min-inline-size: 0;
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
    max-inline-size: min(16rem, 100%);
    position: relative;
    min-block-size: 1.75rem;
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

  /* Keep the pill visually compact while its hit area still reaches the touch-target size. */
  .changed-file-chip::after {
    content: '';
    position: absolute;
    inset-inline: 0;
    inset-block: calc((1.75rem - max(1.75rem, var(--target-size, 1.75rem))) / 2);
  }

  @media (hover: hover) {
    .changed-file-chip:hover {
      background: var(--wash-hover);
      border-color: var(--border);
    }
  }

  .changed-file-chip:active {
    background: var(--wash-press, var(--wash-hover));
  }

  .changed-file-name {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  @container work-cluster (inline-size >= 30rem) {
    .edit-jump-btn {
      padding-inline: var(--sp-2);
      gap: var(--sp-1h);
    }

    .edit-jump-label {
      position: static;
      inline-size: auto;
      block-size: auto;
      overflow: visible;
      clip-path: none;
    }

    .edit-jump-compact-count {
      display: none;
    }
  }

  @container work-cluster (inline-size >= 34rem) {
    .work-summary {
      gap: var(--sp-2);
      inline-size: auto;
      padding-inline: var(--sp-2);
      margin-inline-start: calc(-1 * var(--sp-2));
      margin-inline-end: 0;
    }

    .work-meta {
      gap: var(--sp-2);
    }

    .work-rail {
      margin-inline-start: 6px;
      padding-inline-start: var(--sp-2);
    }

    .reason-summary {
      gap: var(--sp-2);
      padding-inline: var(--sp-2);
    }

    .reason-body {
      padding-inline-start: calc(var(--icon-sm) + var(--sp-2));
    }

    .changed-files-strip {
      padding-inline: 0;
    }
  }
</style>
