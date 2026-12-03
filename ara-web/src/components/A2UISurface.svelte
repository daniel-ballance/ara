<script lang="ts">
  import { isSurfaceWithinBudget, type A2UIActionMessage, type A2UISurfaceState } from '../lib/a2ui';
  import type { CustomA2UIRenderer } from '../lib/customizations.svelte';
  import A2UINode from './A2UINode.svelte';
  import Icon from './Icon.svelte';

  interface Props {
    surface: A2UISurfaceState;
    disabled?: boolean;
    getCustomRenderer?: (kind: string) => CustomA2UIRenderer | undefined;
    customVersion?: number;
    onAction: (msg: A2UIActionMessage) => void;
    onDataChange: (surfaceId: string, nextDataModel: Record<string, unknown>) => void;
    onCopied?: (msg: string) => void;
  }

  let {
    surface,
    disabled = false,
    getCustomRenderer,
    customVersion = 0,
    onAction,
    onDataChange,
    onCopied,
  }: Props = $props();

  const buttonsDisabled = $derived(disabled && !surface.surfaceId.includes(':'));
  const hasRoot = $derived(
    Boolean(Object.prototype.hasOwnProperty.call(surface.components, 'root') && surface.components.root),
  );
  const withinBudget = $derived(isSurfaceWithinBudget(surface));
</script>

<section
  class="a2ui-surface"
  data-timeline-row-kind="surface"
  data-a2ui-surface={surface.surfaceId}
  aria-label="A2UI surface {surface.surfaceId}"
>
  <header class="a2ui-header">
    <span class="a2ui-header-icon" aria-hidden="true">
      <Icon name="layout-dashboard" size={14} />
    </span>
    <span class="a2ui-title">{surface.surfaceId}</span>
    <span class="a2ui-badge mono">A2UI 1.0</span>
  </header>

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
</section>

<style>
  .a2ui-surface {
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface);
    overflow: clip;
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
  }

  .a2ui-badge {
    margin-inline-start: auto;
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .a2ui-body {
    padding: var(--sp-3) var(--sp-4) var(--sp-4);
  }
</style>
