<script module lang="ts">
  const loadA2UIOperational = () => import('@ara/ui/operational/host');
</script>

<script lang="ts">
  import Self from './A2UINode.svelte';
  import Icon from './Icon.svelte';
  import A2UIFormControls from '@ara/ui/visualizers/form-controls';
  import A2UILazyHost from '@ara/ui/visualizers/lazy-host';
  import A2UITabsModal from '@ara/ui/visualizers/tabs-modal';
  import A2UIVisualLeaf, { VISUAL_LEAF_KINDS } from '@ara/ui/visualizers/leaf';
  import { highlightCodeElement } from '../lib/highlight';
  import CustomRendererHost from './a2ui/CustomRendererHost.svelte';
  import type {
    A2UIAccessibility,
    A2UIActionMessage,
    A2UIComponentDef,
    A2UISurfaceState,
  } from '../lib/a2ui';
  import {
    MAX_SURFACE_DEPTH,
    evaluateChecks,
    resolveA2UIChildren,
    resolveButtonAction,
    resolveDynamicString,
    resolveDynamicValue,
  } from '../lib/a2ui';
  import type { CustomA2UIRenderer } from '../lib/customizations.svelte';
  import { resolveA2UIIconName } from '../lib/iconsLazy';
  import { safeMarkdown } from '../lib/markdown';

  interface Props {
    surface: A2UISurfaceState;
    componentId: string;
    basePath?: string;
    itemIndex?: number;
    depth?: number;
    ancestors?: ReadonlySet<string>;
    disabled?: boolean;
    getCustomRenderer?: (kind: string) => CustomA2UIRenderer | undefined;
    customVersion?: number;
    onAction: (msg: A2UIActionMessage) => void;
    onCopied?: (message: string) => void;
    onDataChange: (nextDataModel: Record<string, unknown>) => void;
  }

  let {
    surface,
    componentId,
    basePath = '',
    itemIndex,
    depth = 0,
    ancestors = new Set<string>(),
    disabled = false,
    getCustomRenderer,
    customVersion = 0,
    onAction,
    onDataChange,
    onCopied,
  }: Props = $props();

  const uid = $props.id();

  const comp = $derived<A2UIComponentDef | undefined>(
    Object.prototype.hasOwnProperty.call(surface.components, componentId)
      ? surface.components[componentId]
      : undefined,
  );
  const isCycle = $derived(ancestors.has(componentId));
  const withinBudget = $derived(Boolean(comp && !isCycle && depth <= MAX_SURFACE_DEPTH));
  const nextAncestors = $derived.by(() => {
    const s = new Set(ancestors);
    s.add(componentId);
    return s;
  });
  const kind = $derived(comp?.component ?? '');
  const a11y = $derived<A2UIAccessibility | undefined>(
    comp && typeof comp['@accessibility'] === 'object' && comp['@accessibility'] !== null
      ? (comp['@accessibility'] as A2UIAccessibility)
      : undefined,
  );
  const a11yLabel = $derived(
    a11y?.label !== undefined
      ? resolveDynamicString(a11y.label, surface.dataModel, basePath, itemIndex) || undefined
      : undefined,
  );
  const a11yHidden = $derived(
    a11y?.hidden !== undefined
      ? Boolean(resolveDynamicValue(a11y.hidden, surface.dataModel, basePath, itemIndex))
      : false,
  );
  const a11yLive = $derived(a11y?.live && a11y.live !== 'off' ? a11y.live : undefined);
  const weightStyle = $derived(
    typeof comp?.weight === 'number' && Number.isFinite(comp.weight)
      ? `flex: ${comp.weight} 1 0%;`
      : undefined,
  );

  // Local UI state for Tabs, Modal, ChoicePicker filter, and blurred validation.
  let activeTab = $state(0);
  let pickerFilter = $state('');
  let touched = $state(false);

  function customRendererFor(name: string): CustomA2UIRenderer | undefined {
    void customVersion;
    const lower = name.toLowerCase();
    if (!getCustomRenderer || lower === 'button' || lower === 'action' || lower === 'actionform') return undefined;
    return getCustomRenderer(lower);
  }

  function justifyToCss(val: unknown): string | undefined {
    switch (val) {
      case 'start':
        return 'flex-start';
      case 'center':
        return 'center';
      case 'end':
        return 'flex-end';
      case 'spaceBetween':
        return 'space-between';
      case 'spaceAround':
        return 'space-around';
      case 'spaceEvenly':
        return 'space-evenly';
      case 'stretch':
        return 'stretch';
      default:
        return undefined;
    }
  }

  function alignToCss(val: unknown): string | undefined {
    switch (val) {
      case 'start':
        return 'flex-start';
      case 'center':
        return 'center';
      case 'end':
        return 'flex-end';
      case 'stretch':
        return 'stretch';
      default:
        return undefined;
    }
  }

  function handleButtonClick() {
    if (!comp || !checkResult.valid) return;
    const resolved = resolveButtonAction(
      surface.surfaceId,
      comp.id,
      comp.action,
      surface.dataModel,
      basePath,
      itemIndex,
      surface.initialDataModel,
    );
    if (!resolved) return;
    if (resolved.kind === 'openUrl') {
      window.open(resolved.url, '_blank', 'noopener,noreferrer');
      return;
    }
    if (resolved.kind === 'dataModel') {
      onDataChange(resolved.nextDataModel);
      if (resolved.openUrl) {
        window.open(resolved.openUrl, '_blank', 'noopener,noreferrer');
      }
      return;
    }
    onAction(resolved.message);
  }

  const checkResult = $derived(
    comp?.['@checks']
      ? evaluateChecks(comp['@checks'], surface.dataModel, basePath, itemIndex)
      : { valid: true, errors: [] as string[] },
  );
  const visibleErrors = $derived(touched ? checkResult.errors : []);
</script>

{#if comp && withinBudget && !a11yHidden}
  {@const customRenderer = customRendererFor(kind)}
  {#if customRenderer}
    <CustomRendererHost renderer={customRenderer} {comp} dataModel={surface.dataModel}
      {basePath} {itemIndex} surfaceId={surface.surfaceId}
      {disabled} {weightStyle} {a11yLabel} {a11yLive} {onAction} />

  {:else if kind === 'Show'}
    {@const showChild = Boolean(resolveDynamicValue(comp.when, surface.dataModel, basePath, itemIndex))}
    {@const targetId = showChild ? comp.child : comp.fallback}
    {#if typeof targetId === 'string' && targetId}
      <Self
        {surface}
        componentId={targetId}
        {basePath}
        {itemIndex}
        depth={depth + 1}
        ancestors={nextAncestors}
        {disabled}
        {getCustomRenderer}
        {customVersion}
        {onAction}
        {onDataChange}
        {onCopied}
      />
    {/if}

  {:else if kind === 'Card'}
    <div class="a2ui-card" style={weightStyle} aria-label={a11yLabel} aria-live={a11yLive}>
      {#if typeof comp.child === 'string'}
        <Self
          {surface}
          componentId={comp.child}
          {basePath}
          {itemIndex}
          depth={depth + 1}
          ancestors={nextAncestors}

          {disabled}
          {getCustomRenderer}
          {customVersion}
          {onAction}
          {onDataChange}
          {onCopied}
        />
      {/if}
    </div>

  {:else if kind === 'Column' || kind === 'Row' || kind === 'List'}
    {@const isRow =
      kind === 'Row' ||
      (kind === 'List' &&
        resolveDynamicString(comp.direction, surface.dataModel, basePath, itemIndex) === 'horizontal')}
    {@const entries = resolveA2UIChildren(comp.children, surface.dataModel, basePath, itemIndex)}
    {@const jc = justifyToCss(comp.justify)}
    {@const ai = alignToCss(comp.align)}
    <div
      class={isRow ? 'a2ui-row' : 'a2ui-column'}
      class:a2ui-list={kind === 'List'}
      role={kind === 'List' && entries.length ? 'list' : undefined}
      style="{weightStyle ?? ''}{jc ? `justify-content:${jc};` : ''}{ai ? `align-items:${ai};` : ''}"
      aria-label={a11yLabel}
      aria-live={a11yLive}
    >
      {#each entries as entry (entry.key)}
        {#snippet child()}
          <Self
            {surface}
            componentId={entry.id}
            basePath={entry.childBasePath}
            itemIndex={entry.childIndex}
            depth={depth + 1}
            ancestors={nextAncestors}
  
            {disabled}
            {getCustomRenderer}
            {customVersion}
            {onAction}
            {onDataChange}
            {onCopied}
          />
        {/snippet}
        {#if kind === 'List'}
          <div role="listitem" class="a2ui-list-item">{@render child()}</div>
        {:else}
          {@render child()}
        {/if}
      {/each}
    </div>

  {:else if kind === 'Divider'}
    {@const axis = resolveDynamicString(comp.axis, surface.dataModel, basePath, itemIndex) || 'horizontal'}
    <hr
      class="a2ui-divider"
      data-axis={axis}
      aria-orientation={axis === 'vertical' ? 'vertical' : 'horizontal'}
    />

  {:else if kind === 'Text'}
    {@const txt = resolveDynamicString(comp.text, surface.dataModel, basePath, itemIndex)}
    {@const variant = resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) || 'body'}
    <div
      class="a2ui-text markdown-body"
      class:a2ui-caption={variant === 'caption'}
      style={weightStyle}
      aria-label={a11yLabel}
      aria-live={a11yLive}
      use:safeMarkdown={{ text: txt, onCopied }}
    ></div>

  {:else if kind === 'Icon'}
    {@const iconVal = resolveDynamicValue(comp.name, surface.dataModel, basePath, itemIndex)}
    {@const customSvgPath =
      iconVal && typeof iconVal === 'object' && 'svgPath' in iconVal
        ? resolveDynamicString((iconVal as { svgPath: unknown }).svgPath, surface.dataModel, basePath, itemIndex).trim()
        : ''}
    <span
      class="a2ui-icon"
      role="img"
      style={weightStyle}
      aria-label={a11yLabel ?? (typeof iconVal === 'string' ? iconVal : 'icon')}
    >
      {#if typeof iconVal === 'string'}
        <Icon name={resolveA2UIIconName(iconVal)} size={16} />
      {:else if customSvgPath}
        <svg class="ara-icon" viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
          <path d={customSvgPath} fill="currentColor" />
        </svg>
      {:else}
        <Icon name="diamond" size={16} />
      {/if}
    </span>

  {:else if VISUAL_LEAF_KINDS.has(kind)}
    <A2UIVisualLeaf {comp} dataModel={surface.dataModel} {basePath} {itemIndex} {weightStyle}
      {a11yLabel} {onCopied} highlight={highlightCodeElement} />

  {:else if kind === 'Button'}
    {@const variant = resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) || 'default'}
    {@const isBlocked = disabled || !checkResult.valid}
    <button
      type="button"
      class={variant === 'primary'
        ? 'btn btn-primary btn-sm a2ui-btn'
        : variant === 'borderless'
          ? 'btn btn-ghost btn-sm a2ui-btn'
          : 'btn btn-secondary btn-sm a2ui-btn'}
      style={weightStyle}
      disabled={isBlocked}
      aria-label={a11yLabel}
      onclick={handleButtonClick}
    >
      {#if typeof comp.child === 'string'}
        <Self
          {surface}
          componentId={comp.child}
          {basePath}
          {itemIndex}
          depth={depth + 1}
          ancestors={nextAncestors}

          {disabled}
          {getCustomRenderer}
          {customVersion}
          {onAction}
          {onDataChange}
          {onCopied}
        />
      {:else}
        Action
      {/if}
    </button>

  {:else if kind === 'TextField' || kind === 'CheckBox' || kind === 'ChoicePicker' || kind === 'Slider' || kind === 'DateTimeInput'}
    <A2UIFormControls {comp} {surface} {uid} {basePath} {itemIndex} {disabled} {a11yLabel} {weightStyle}
      bind:pickerFilter bind:touched {visibleErrors} {onDataChange} />

  {:else if kind === 'Tabs' || kind === 'Modal'}
    {#snippet renderChild(childId: string)}
      <Self {surface} componentId={childId} {basePath} {itemIndex} depth={depth + 1}
        ancestors={nextAncestors} {disabled} {getCustomRenderer} {customVersion}
        {onAction} {onDataChange} {onCopied} />
    {/snippet}
    <A2UITabsModal {comp} {surface} {uid} {basePath} {itemIndex} {disabled} {a11yLabel} {weightStyle}
      bind:activeTab {renderChild} />

  {:else if kind === 'DataGrid' || kind === 'RecordView' || kind === 'ActionForm'}
    <A2UILazyHost
      loader={loadA2UIOperational}
      label="Loading control…"
      props={{ comp, surface, basePath, itemIndex, disabled, a11yLabel, weightStyle, onAction, onDataChange }}
    />

  {:else}
    <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
    <pre class="code-scroll" role="region" aria-label="A2UI component JSON" tabindex="0"><code>{JSON.stringify(comp, null, 2)}</code></pre>
  {/if}
{/if}

<style>
  .a2ui-card {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2h);
    padding: var(--sp-3h) var(--sp-4);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-lg);
    background: var(--surface-raised);
    min-inline-size: 0;
  }

  .a2ui-column {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    min-inline-size: 0;
  }

  @container stage (inline-size < 34rem) {
    .a2ui-column {
      gap: var(--sp-2h);
    }
    .a2ui-card {
      padding: var(--sp-3);
    }
  }

  @container workspace (inline-size < 34rem) {
    .a2ui-column {
      gap: var(--sp-2h);
    }
    .a2ui-card {
      padding: var(--sp-3);
    }
  }

  .a2ui-row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2h);
    align-items: center;
  }

  .a2ui-row:has(> :global(.a2ui-metric)) {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 10rem), 1fr));
    align-items: stretch;
  }

  /* Keep 4-KPI summary strips balanced (4-up wide -> 2x2 medium -> 1-up ultra-narrow)
   * so narrow 3-pane iPad / Duo splits never cram 4 columns or orphan a 4th card. */
  .a2ui-row:has(> :global(.a2ui-metric:nth-child(4):last-child)) {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }

  @container a2ui-surface (inline-size < 38rem) {
    .a2ui-row:has(> :global(.a2ui-metric:nth-child(4):last-child)) {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }

  @container a2ui-surface (inline-size < 18rem) {
    .a2ui-row:has(> :global(.a2ui-metric:nth-child(4):last-child)) {
      grid-template-columns: minmax(0, 1fr);
    }
  }

  .a2ui-row > :global(.a2ui-card) {
    flex: 1 1 15rem;
    align-self: stretch;
  }

  .a2ui-row > :global(.a2ui-metric) {
    align-self: stretch;
    min-inline-size: 0;
  }

  .a2ui-card :global(.a2ui-metric) {
    background: var(--surface);
  }

  .a2ui-divider {
    border: 0;
    border-block-start: 1px solid var(--border-faint);
    margin: var(--sp-1) 0;
  }

  .a2ui-divider[data-axis='vertical'] {
    border-block-start: 0;
    border-inline-start: 1px solid var(--border-faint);
    align-self: stretch;
    margin: 0 var(--sp-1);
  }

  .a2ui-list-item { min-inline-size: 0; }

  .a2ui-text {
    font-size: var(--text-sm);
    color: var(--text);
    line-height: 1.5;
  }

  .a2ui-text :global(> :first-child) {
    margin-block-start: 0;
  }

  .a2ui-text :global(> :last-child) {
    margin-block-end: 0;
  }

  .a2ui-text :global(h2) {
    font-size: var(--text-md);
    font-weight: 600;
    letter-spacing: var(--tracking-tight);
    margin: 0 0 var(--sp-1);
    line-height: 1.3;
  }

  .a2ui-text :global(h3) {
    font-size: var(--text-sm);
    font-weight: 600;
    margin: 0 0 var(--sp-0h);
    line-height: 1.35;
  }

  .a2ui-text :global(p) {
    margin: 0 0 var(--sp-1h);
  }

  .a2ui-caption {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .a2ui-icon {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    color: var(--icon-muted);
  }

  .a2ui-btn :global(.a2ui-text),
  .a2ui-btn :global(.a2ui-icon) {
    color: inherit;
    font-size: inherit;
  }
</style>
