<script lang="ts">
  import { isSurfaceWithinBudget, type A2UIActionMessage, type A2UISurfaceState } from '../lib/a2ui';
  import type { CustomA2UIRenderer } from '../lib/customizations.svelte';
  import type { SurfaceInteraction } from '../lib/types';
  import A2UINode from './A2UINode.svelte';
  import Icon from './Icon.svelte';

  interface Props {
    surface: A2UISurfaceState;
    instanceId?: string | null;
    title?: string | null;
    disabled?: boolean;
    stale?: boolean;
    embedded?: boolean;
    compact?: boolean;
    lastInteraction?: SurfaceInteraction | null;
    getCustomRenderer?: (kind: string) => CustomA2UIRenderer | undefined;
    customVersion?: number;
    onAction: (msg: A2UIActionMessage) => void;
    onDataChange: (surfaceId: string, nextDataModel: Record<string, unknown>) => void;
    onPin?: () => void;
    onCopied?: (msg: string) => void;
  }

  let {
    surface,
    instanceId = null,
    title = null,
    disabled = false,
    stale = false,
    embedded = false,
    compact = false,
    lastInteraction = null,
    getCustomRenderer,
    customVersion = 0,
    onAction,
    onDataChange,
    onPin,
    onCopied,
  }: Props = $props();

  // Only disable controls when explicitly stale (expired extension) or legacy non-instance busy lock.
  const buttonsDisabled = $derived(stale || (!instanceId && disabled && !surface.surfaceId.includes(':')));
  const hasRoot = $derived(
    Boolean(Object.prototype.hasOwnProperty.call(surface.components, 'root') && surface.components.root),
  );
  const withinBudget = $derived(isSurfaceWithinBudget(surface));
</script>

<section
  class="a2ui-surface"
  class:embedded
  class:compact
  data-timeline-row-kind={embedded ? undefined : 'surface'}
  data-a2ui-surface={surface.surfaceId}
  data-stale={stale || undefined}
  aria-label={title || `A2UI surface ${surface.surfaceId}`}
>
  {#if !embedded}
    <header class="a2ui-header">
      <span class="a2ui-header-icon" aria-hidden="true">
        <Icon name="layout-dashboard" size={14} />
      </span>
      <span class="a2ui-title">{title || surface.surfaceId}</span>
      {#if stale}
        <span class="a2ui-stale-pill">Expired</span>
      {/if}
      {#if onPin}
        <button
          type="button"
          class="a2ui-pin-btn"
          onclick={onPin}
          title="Pin to Canvas"
          aria-label="Pin {title || surface.surfaceId} to Canvas"
        >
          <Icon name="pin" size={12} />
          <span>Pin to Canvas</span>
        </button>
      {:else}
        <span class="a2ui-badge mono">A2UI 1.0</span>
      {/if}
    </header>
  {/if}

  <div class="a2ui-body">
    {#if !withinBudget}
      <p role="status">This surface exceeds the display limit.</p>
    {:else if hasRoot}
      <A2UINode
        {surface}
        componentId="root"
        {onCopied}
        disabled={buttonsDisabled}
        {getCustomRenderer}
        {customVersion}
        {onAction}
        onDataChange={(nextModel) => onDataChange(surface.surfaceId, nextModel)}
      />
    {:else}
      <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
      <pre class="code-scroll" role="region" aria-label="A2UI surface JSON" tabindex="0"><code>{JSON.stringify(surface, null, 2)}</code></pre>
    {/if}
  </div>

  {#if lastInteraction}
    <div class="a2ui-interaction-strip" data-status={lastInteraction.status}>
      <Icon
        name={['failed', 'expired'].includes(lastInteraction.status) ? 'triangle-alert' : 'check'}
        size={12}
      />
      <span>
        {#if lastInteraction.status === 'queued'}
          Queued steer: {lastInteraction.label || lastInteraction.actionId}
        {:else if lastInteraction.status === 'completed'}
          Done: {lastInteraction.label || lastInteraction.actionId}
        {:else if lastInteraction.status === 'failed'}
          Failed: {lastInteraction.label || lastInteraction.actionId}
        {:else if lastInteraction.status === 'expired'}
          Expired — re-run command to refresh
        {:else}
          Sent: {lastInteraction.label || lastInteraction.actionId}
        {/if}
      </span>
    </div>
  {/if}
</section>

<style>
  .a2ui-surface {
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface);
    overflow: clip;
  }

  .a2ui-surface.embedded {
    border: none;
    border-radius: 0;
    background: transparent;
  }

  .a2ui-surface.compact .a2ui-body {
    padding: var(--sp-2) var(--sp-3) var(--sp-3);
  }

  .a2ui-header {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-block-size: 2.25rem;
    padding-inline: var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
  }

  .a2ui-header-icon {
    display: grid;
    place-items: center;
    color: var(--icon-muted);
  }

  .a2ui-title {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
    min-inline-size: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .a2ui-stale-pill {
    font-size: var(--text-2xs);
    padding: 0.1rem 0.45rem;
    border-radius: var(--r-full);
    background: var(--warning-surface, color-mix(in srgb, var(--warning) 14%, transparent));
    color: var(--warning);
    font-weight: 500;
  }

  .a2ui-pin-btn {
    margin-inline-start: auto;
    display: inline-flex;
    align-items: center;
    gap: 0.3rem;
    padding: 0.2rem 0.55rem;
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-xs);
    font-weight: 500;
    cursor: pointer;
    flex-shrink: 0;
    transition: color var(--dur-1), border-color var(--dur-1), background var(--dur-1);
  }

  .a2ui-pin-btn:hover {
    color: var(--text);
    border-color: var(--border);
    background: var(--surface-hover, var(--surface-raised));
  }

  .a2ui-interaction-strip {
    display: flex;
    align-items: center;
    gap: 0.35rem;
    padding: 0.35rem var(--sp-3);
    border-block-start: 1px solid var(--border-faint);
    font-size: var(--text-xs);
    color: var(--text-muted);
    background: color-mix(in srgb, var(--surface-raised, var(--surface)) 65%, transparent);
  }

  .a2ui-interaction-strip[data-status='expired'] {
    color: var(--warning);
  }

  .a2ui-badge {
    margin-inline-start: auto;
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .a2ui-body {
    padding: var(--sp-3) var(--sp-4) var(--sp-4);
    container: a2ui-surface / inline-size;
  }

  @container stage (inline-size < 34rem) {
    .a2ui-body {
      padding: var(--sp-2h) var(--sp-3);
    }
  }

  @container workspace (inline-size < 34rem) {
    .a2ui-body {
      padding: var(--sp-2h) var(--sp-3);
    }
  }
</style>
