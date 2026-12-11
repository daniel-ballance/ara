<script lang="ts">
  import {
    PERMISSION_MODE_OPTIONS, REASONING_EFFORT_OPTIONS, formatEffortLabel,
    formatPermissionMode, formatPrettyModel,
  } from '../lib/format';
  import type { PermissionMode, ReasoningEffort, StatusChip, UsageTotals } from '../lib/types';
  import ComposerChoiceMenu from './ComposerChoiceMenu.svelte';
  import Icon from './Icon.svelte';

  let {
    effortOpen = $bindable(), permOpen = $bindable(), mobileTrayOpen = $bindable(),
    connected, isRunning, modelLabel, modelDisplayName, reasoningEffort, permissionMode,
    contextMetrics, contextWindow, usage, statusChips, coarsePointer, touchOnly, touchKeyboardPrimary,
    hasInput, onOpenModelPicker, onSetReasoningEffort, onSetPermissionMode, onAttach, onSteer, onCancel,
  }: {
    effortOpen: boolean;
    permOpen: boolean;
    mobileTrayOpen: boolean;
    connected: boolean;
    isRunning: boolean;
    modelLabel: string;
    modelDisplayName: string | null;
    reasoningEffort: ReasoningEffort | null;
    permissionMode: PermissionMode;
    contextMetrics: { pct: number | null; total: string; warn: boolean } | null;
    contextWindow: number | null;
    usage: UsageTotals;
    statusChips: StatusChip[];
    coarsePointer: boolean;
    touchOnly: boolean;
    touchKeyboardPrimary: boolean;
    hasInput: boolean;
    onOpenModelPicker: () => void;
    onSetReasoningEffort: (effort: ReasoningEffort | null) => Promise<boolean> | void;
    onSetPermissionMode: (mode: PermissionMode) => Promise<boolean> | void;
    onAttach: () => void;
    onSteer: () => void;
    onCancel: () => void;
  } = $props();

  let effortMenu: { closeMenu: () => void } | undefined = $state();
  let permMenu: { closeMenu: () => void } | undefined = $state();

  const prettyModel = $derived(formatPrettyModel(modelLabel, modelDisplayName));
  const compactModel = $derived(prettyModel.replace(/\s*\([^)]*\)\s*$/, '').trim() || prettyModel);
  const effortLabel = $derived(formatEffortLabel(reasoningEffort));
  const permLabel = $derived(formatPermissionMode(permissionMode));


  const hasCustomMobileOptions = $derived(
    reasoningEffort !== null || permissionMode !== 'auto',
  );
</script>

<div class="composer-footer">
  <div class="composer-controls-left">
    <button
      type="button"
      class="btn btn-ghost btn-sm model-pill"
      aria-label={`Switch model (${prettyModel})`}
      onclick={onOpenModelPicker}
      disabled={!connected || isRunning}
      title={touchOnly
        ? `${prettyModel} (${modelLabel}) · Switch model`
        : `${prettyModel} (${modelLabel}) · Switch model (⌘⇧M)`}
    >
      <span class="model-pill-text model-pill-full">{prettyModel}</span>
      <span class="model-pill-text model-pill-short" aria-hidden="true">{compactModel}</span>
      <Icon name="chevron-down" size={12} />
    </button>

    <ComposerChoiceMenu
      bind:this={effortMenu} bind:open={effortOpen}
      title="Reasoning effort" triggerId="ara-reasoning-effort-trigger"
      menuId="ara-reasoning-effort-menu" titleId="effort-sheet-title"
      closeLabel="Close reasoning effort menu" label={effortLabel}
      value={reasoningEffort} options={REASONING_EFFORT_OPTIONS}
      disabled={!connected || isRunning} {coarsePointer}
      onBeforeOpen={() => permMenu?.closeMenu()} onSelect={onSetReasoningEffort}
    />
    <ComposerChoiceMenu
      bind:this={permMenu} bind:open={permOpen}
      title="Permission mode" triggerId="ara-permission-mode-trigger"
      menuId="ara-permission-mode-menu" titleId="perm-sheet-title"
      closeLabel="Close permission mode menu" label={permLabel}
      value={permissionMode} options={PERMISSION_MODE_OPTIONS} permission
      disabled={!connected || isRunning} {coarsePointer}
      onBeforeOpen={() => effortMenu?.closeMenu()} onSelect={onSetPermissionMode}
    />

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
    <button
      type="button"
      class="compact-options-btn"
      data-custom={hasCustomMobileOptions ? 'true' : undefined}
      aria-expanded={mobileTrayOpen}
      aria-label={mobileTrayOpen
        ? 'Collapse composer options'
        : `Composer options (${compactModel}, ${effortLabel}, ${permLabel})`}
      title={mobileTrayOpen ? 'Collapse options' : `${compactModel} · ${effortLabel} · ${permLabel}`}
      onclick={() => {
        mobileTrayOpen = !mobileTrayOpen;
      }}
    >
      <span class="compact-options-label">{compactModel}</span>
      <Icon name={mobileTrayOpen ? 'chevron-down' : 'chevrons-up-down'} size={11} />
    </button>
    <button
      type="button"
      class="icon-btn attach-btn"
      onclick={onAttach}
      disabled={!connected}
      aria-label="Attach images or files"
      title={touchOnly ? 'Attach images or files' : 'Attach images or files (or paste from clipboard)'}
    >
      <Icon name="paperclip" size={15} />
    </button>
    {#if !touchKeyboardPrimary}
      <span class="enter-hint">
        {isRunning ? 'Enter steers · ⌥Enter queues' : 'Enter to send · ⇧Tab effort'}
      </span>
    {/if}
    {#if isRunning && hasInput}
      <button
        type="button"
        class="send-btn"
        data-mode="steer"
        onclick={onSteer}
        aria-label="Steer running turn"
        title={touchOnly ? 'Steer running turn' : 'Steer mid-run (Enter)'}
      >
        <Icon name="zap" size={14} />
      </button>
    {/if}
    {#if isRunning}
      <button
        type="button"
        class="send-btn"
        data-mode="stop"
        onclick={onCancel}
        aria-label="Stop generation"
        title={touchOnly ? 'Stop generation' : 'Stop (Esc)'}
      >
        <Icon name="square" size={11} />
      </button>
    {:else}
      <button
        type="submit"
        class="send-btn"
        disabled={!connected || !hasInput}
        aria-label="Send message"
        title={touchOnly ? 'Send message' : 'Send (Enter)'}
      >
        <Icon name="arrow-up" size={16} />
      </button>
    {/if}
  </div>
</div>

<style>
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
    max-inline-size: min(46vw, 19rem);
    font-family: var(--font-sans);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
    padding-inline: var(--sp-2);
    margin-inline-start: calc(-1 * var(--sp-2));
  }

  @media (hover: hover) {
    .model-pill:hover:not(:disabled) {
      color: var(--text);
    }
  }

  .model-pill:active:not(:disabled) {
    background: var(--wash-press);
    color: var(--text);
  }

  .model-pill-text {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .model-pill-short {
    display: none;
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

  .compact-options-btn {
    display: none;
    align-items: center;
    gap: 3px;
    max-inline-size: 6.25rem;
    min-inline-size: 0;
    block-size: 2rem;
    min-block-size: 2rem;
    padding-inline: 0.45rem;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-full);
    background: var(--surface);
    color: var(--text-muted);
    font-size: var(--text-2xs);
    font-weight: 500;
    cursor: pointer;
    flex-shrink: 0;
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .compact-options-btn[data-custom='true'] {
    border-color: var(--accent-border);
    background: var(--accent-surface);
    color: var(--accent-text);
  }

  .compact-options-btn:active {
    background: var(--wash-press);
    color: var(--text);
  }

  .compact-options-label {
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .enter-hint {
    font-size: var(--text-2xs);
    color: var(--text-faint);
  }

  @container workspace (inline-size < 36rem) {
    .enter-hint,
    .ctx-tok-extra {
      display: none;
    }
  }

  @media (hover: none) and (pointer: coarse) {
    .enter-hint {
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

  @media (hover: hover) {
    .send-btn:hover:not(:disabled) {
      background: color-mix(in oklab, var(--accent) 88%, var(--ink));
    }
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

  .send-btn[data-mode='steer'] {
    background: color-mix(in oklab, var(--warn) 20%, transparent);
    color: var(--warn-text);
  }

  @container workspace (inline-size < 34rem) {

    .composer-footer {
      gap: 4px;
    }

    .composer-controls-left {
      flex-wrap: wrap;
      gap: 2px var(--sp-1);
      overflow: visible;
    }

    .model-pill {
      max-inline-size: min(9rem, 32cqi);
      min-inline-size: 0;
      min-block-size: 2rem;
      block-size: 2rem;
      padding-inline: 0.4rem;
      margin-inline-start: -0.4rem;
    }

    .model-pill-full {
      display: none;
    }

    .model-pill-short {
      display: inline;
    }

    .composer-controls-right {
      align-self: end;
      gap: 6px;
    }

    .attach-btn,
    .send-btn {
      min-inline-size: 2rem;
      min-block-size: 2rem;
      inline-size: 2rem;
      block-size: 2rem;
    }

    :global(.composer-box[data-compact-idle='true']) .composer-footer,
    :global(.composer-box[data-compact-idle='true']) .composer-controls-right {
      display: contents;
    }

    :global(.composer-box[data-compact-idle='true']) .composer-controls-left {
      display: none;
    }

    :global(.composer-box[data-compact-idle='true']) .attach-btn {
      order: 1;
      flex-shrink: 0;
    }

    :global(.composer-box[data-compact-idle='true']) .compact-options-btn {
      display: inline-flex;
      order: 3;
    }

    :global(.composer-box[data-compact-idle='true']) .send-btn {
      order: 4;
      flex-shrink: 0;
    }

    /* Keep the explicit collapse control compact when options are expanded. */
    :global(.composer-box:not([data-compact-idle='true'])) .compact-options-btn[aria-expanded='true'] {
      display: inline-grid;
      place-items: center;
      inline-size: 2rem;
      padding-inline: 0;
      border-color: transparent;
      background: transparent;
    }

    :global(.composer-box:not([data-compact-idle='true'])) .compact-options-btn[aria-expanded='true'] .compact-options-label {
      display: none;
    }
  }

  @container workspace (inline-size < 30rem) {
    .composer-controls-left .chip, .ctx-meter {
      max-inline-size: 100%;
      white-space: normal;
      overflow-wrap: anywhere;
    }
  }

  /* Trim the idle pill on narrow panes such as the folded Duo. */
  @container workspace (inline-size < 25rem) {
    :global(.composer-box[data-compact-idle='true']) .compact-options-btn {
      max-inline-size: 5rem;
      padding-inline: 0.35rem;
    }
  }
  @media (pointer: coarse) {
    .model-pill,
    .compact-options-btn,
    .attach-btn,
    .send-btn {
      position: relative;
    }

    .model-pill::after,
    .compact-options-btn::after,
    .attach-btn::after,
    .send-btn::after {
      content: '';
      position: absolute;
      inset-block: -6px;
      inset-inline: -2px;
    }
  }

  :global(:is(:root, .app-shell)[data-keyboard-open='true']) .composer-controls-left,
  :global(:is(:root, .app-shell)[data-keyboard-open='true']) .enter-hint {
    display: none;
  }

  :global(:is(:root, .app-shell)[data-keyboard-open='true']) .composer-footer {
    flex-shrink: 0;
    gap: 4px;
  }

  :global(:is(:root, .app-shell)[data-keyboard-open='true']) .composer-controls-right {
    gap: 4px;
  }

  :global(:is(:root, .app-shell)[data-keyboard-open='true']) .attach-btn,
  :global(:is(:root, .app-shell)[data-keyboard-open='true']) .send-btn {
    min-inline-size: 2rem;
    min-block-size: 2rem;
    inline-size: 2rem;
    block-size: 2rem;
  }
</style>
