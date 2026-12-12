<script lang="ts">
  import type { Snippet } from 'svelte';
  import { attachBackdropLightDismiss } from '../lib/sheet';
  import {
    PERMISSION_MODE_OPTIONS, REASONING_EFFORT_OPTIONS, formatEffortLabel,
    formatPermissionMode, formatPrettyModel,
  } from '../lib/format';
  import type { PermissionMode, ReasoningEffort, StatusChip, UsageTotals } from '../lib/types';
  import ComposerChoiceMenu from './ComposerChoiceMenu.svelte';
  import Icon from './Icon.svelte';

  let {
    input,
    connected, isRunning, modelLabel, modelDisplayName, reasoningEffort, permissionMode,
    contextMetrics, contextWindow, usage, statusChips, coarsePointer, touchOnly,
    hasInput, onOpenModelPicker, onSetReasoningEffort, onSetPermissionMode, onAttach, onSteer, onCancel,
  }: {
    input: Snippet;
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

  let dialog: HTMLDialogElement;
  $effect(() => attachBackdropLightDismiss(dialog));
  const warnings = $derived(statusChips.filter(chip => chip.tone === 'warning' || chip.tone === 'error'));
</script>

{#if permissionMode !== 'auto' || contextMetrics?.warn || warnings.length}
  <div class="alerts" role="status">
    {#if permissionMode !== 'auto'}<span>{permLabel}</span>{/if}
    {#if contextMetrics?.warn}<span>{contextMetrics.pct}% context used</span>{/if}
    {#each warnings as chip}
      <span class="chip" data-tone={chip.tone}>{chip.label}</span>
    {/each}
  </div>
{/if}

<div class="composer-row">
  <button type="button" class="icon-btn options" aria-haspopup="dialog"
    aria-label={`Composer options (${compactModel}, ${effortLabel}, ${permLabel})`}
    title={`Attach files or change settings · ${prettyModel} · ${effortLabel} · ${permLabel}`}
    onclick={() => dialog.showModal()}>
    <Icon name="plus" size={20} />
  </button>
  {@render input()}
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

<dialog bind:this={dialog} class="modal-dialog mobile-sheet" aria-label="Composer options" closedby="any">
  <!-- svelte-ignore a11y_autofocus -->
  <header tabindex="-1" data-sheet-focus-root="" autofocus={coarsePointer ? true : undefined}>
    <h2>Message options</h2>
    <button type="button" class="icon-btn" aria-label="Close options" onclick={() => dialog.close()}>
      <Icon name="x" size={16} />
    </button>
  </header>
  <div class="choices">
    <button type="button" class="btn btn-ghost attach-btn" disabled={!connected}
      onclick={() => { dialog.close(); onAttach(); }} aria-label="Attach images or files">
      <Icon name="paperclip" size={16} /> Attach images or files
    </button>
    <button
      type="button"
      class="btn btn-ghost btn-sm model-pill"
      aria-label={`Switch model (${prettyModel})`}
      onclick={() => { dialog.close(); onOpenModelPicker(); }}
      disabled={!connected || isRunning}
      title={touchOnly
        ? `${prettyModel} (${modelLabel}) · Switch model`
        : `${prettyModel} (${modelLabel}) · Switch model (⌘⇧M)`}
    >
      Model <span>{prettyModel}</span>
      <Icon name="chevron-down" size={12} />
    </button>

    <ComposerChoiceMenu
      bind:this={effortMenu}
      title="Reasoning effort" triggerId="ara-reasoning-effort-trigger"
      menuId="ara-reasoning-effort-menu" titleId="effort-sheet-title"
      closeLabel="Close reasoning effort menu" label={effortLabel}
      value={reasoningEffort} options={REASONING_EFFORT_OPTIONS}
      disabled={!connected || isRunning} {coarsePointer}
      onBeforeOpen={() => permMenu?.closeMenu()} onSelect={onSetReasoningEffort}
    />
    <ComposerChoiceMenu
      bind:this={permMenu}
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
        title={(contextWindow
          ? `${usage.lastInputTokens.toLocaleString()} / ${contextWindow.toLocaleString()} context tokens (${usage.totalTokens.toLocaleString()} session total)`
          : `${usage.totalTokens.toLocaleString()} tokens used`) + (usage.reasoningTokens ? ` · ${usage.reasoningTokens.toLocaleString()} reasoning tokens` : '')}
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
</dialog>

<style>
  .composer-row {
    display: flex;
    gap: var(--sp-1);
    align-items: flex-end;
  }
  .options, .send-btn { flex: none; inline-size: 2.75rem; block-size: 2.75rem; }
  .options { border-radius: var(--r-full); }
  .alerts {
    display: flex;
    gap: var(--sp-3);
    padding: var(--sp-1) var(--sp-3) 0;
    color: var(--warn-text);
    font-size: var(--text-xs);
    overflow-x: auto;
    white-space: nowrap;
  }
  @media (width > 34rem) {
    dialog { inline-size: min(92vw, 26rem); }
  }
  header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: var(--sp-2) var(--sp-3);
  }
  h2 { font-size: var(--text-md); }
  .choices {
    display: flex;
    flex-direction: column;
    padding: 0 var(--sp-2) var(--sp-2);
    overflow-y: auto;
  }
  .choices .btn {
    min-block-size: 2.75rem;
    justify-content: flex-start;
    gap: var(--sp-2);
    font-size: var(--text-sm);
    padding-inline: var(--sp-3);
    text-align: start;
  }
  .model-pill { block-size: auto; }
  .model-pill span {
    color: var(--text-muted);
    margin-inline-start: auto;
    white-space: normal;
    overflow-wrap: anywhere;
    text-align: end;
  }
  .ctx-meter, .choices .chip { margin: var(--sp-2) var(--sp-3); }
  .choices .chip { white-space: normal; overflow-wrap: anywhere; }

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

  .send-btn {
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

  @media (hover: hover) and (pointer: fine) {
    .send-btn { scale: 0.86; }
  }
</style>
