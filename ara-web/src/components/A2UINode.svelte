<script module lang="ts">
  const loadA2UIChart = () => import('./a2ui/A2UIChart.svelte');
  const loadA2UIGeoMap = () => import('./a2ui/A2UIGeoMap.svelte');
  const loadA2UIDiagram = () => import('./a2ui/A2UIDiagram.svelte');
</script>

<script lang="ts">
  import Self from './A2UINode.svelte';
  import Icon from './Icon.svelte';
  import A2UICodeBlock from './a2ui/A2UICodeBlock.svelte';
  import A2UILazyHost from './a2ui/A2UILazyHost.svelte';
  import A2UIMetric from './a2ui/A2UIMetric.svelte';
  import A2UISegmentedBar, { type SegmentItem } from './a2ui/A2UISegmentedBar.svelte';
  import A2UITable, { type TableColumn } from './a2ui/A2UITable.svelte';
  import type {
    A2UIAccessibility,
    A2UIActionMessage,
    A2UIComponentDef,
    A2UISurfaceState,
  } from '../lib/a2ui';
  import {
    MAX_SURFACE_DEPTH,
    evaluateChecks,
    isDataBinding,
    resolveA2UIChildren,
    resolveButtonAction,
    resolveDynamicString,
    resolveDynamicValue,
    safeHref,
    setJsonPointer,
  } from '../lib/a2ui';
  import type { CustomA2UIRenderer, CustomRendererCleanup } from '../lib/customizations.svelte';
  import { resolveA2UIIconName } from '../lib/icons';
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
  let dialogEl = $state<HTMLDialogElement | null>(null);

  const IMAGE_FITS: Record<string, string> = {
    contain: 'contain',
    cover: 'cover',
    fill: 'fill',
    none: 'none',
    scaleDown: 'scale-down',
  };

  function customRendererFor(name: string): CustomA2UIRenderer | undefined {
    void customVersion;
    const lower = name.toLowerCase();
    if (!getCustomRenderer || lower === 'button' || lower === 'action') return undefined;
    return getCustomRenderer(lower);
  }

  interface MountCustomParams {
    renderer: CustomA2UIRenderer;
    comp: A2UIComponentDef;
    surfaceId: string;
    disabled: boolean;
  }

  function mountCustom(node: HTMLElement, initial: MountCustomParams) {
    let cleanup: CustomRendererCleanup;
    let currentRenderer = initial.renderer;

    function runCleanup() {
      try {
        if (typeof cleanup === 'function') cleanup();
        else if (cleanup && typeof cleanup === 'object' && typeof cleanup.destroy === 'function') {
          cleanup.destroy();
        }
      } catch {
        // ignore cleanup errors from custom renderers
      }
      cleanup = undefined;
    }

    function renderFallback(err: unknown, c: A2UIComponentDef) {
      node.textContent = '';
      const msg = document.createElement('p');
      msg.className = 'a2ui-custom-error';
      msg.textContent = `Custom renderer failed: ${err instanceof Error ? err.message : String(err)}`;
      const pre = document.createElement('pre');
      pre.className = 'code-scroll';
      pre.textContent = JSON.stringify(c, null, 2);
      node.append(msg, pre);
    }

    function mount(params: MountCustomParams) {
      runCleanup();
      node.textContent = '';
      currentRenderer = params.renderer;
      try {
        cleanup = params.renderer(node, params.comp, {
          surfaceId: params.surfaceId,
          disabled: params.disabled,
          onAction: (name, context, userMessage) =>
            onAction({
              version: '1.0',
              action: {
                name,
                surfaceId: params.surfaceId,
                sourceComponentId: params.comp.id,
                timestamp: new Date().toISOString(),
                context: context ?? {},
                ...(userMessage ? { userMessage } : {}),
              },
            }),
        });
      } catch (err) {
        renderFallback(err, params.comp);
      }
    }

    mount(initial);

    return {
      update(next: MountCustomParams) {
        if (
          next.renderer === currentRenderer &&
          cleanup &&
          typeof cleanup === 'object' &&
          typeof cleanup.update === 'function'
        ) {
          try {
            cleanup.update(next.comp);
            return;
          } catch (err) {
            renderFallback(err, next.comp);
            return;
          }
        }
        mount(next);
      },
      destroy() {
        runCleanup();
      },
    };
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

  function writeBoundValue(bindingDef: unknown, nextVal: unknown) {
    if (!isDataBinding(bindingDef)) return;
    const nextModel = setJsonPointer(surface.dataModel, bindingDef['@path'], nextVal, basePath);
    onDataChange(nextModel);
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

  function openModal() {
    if (dialogEl && !dialogEl.open) {
      dialogEl.showModal();
    }
  }

  function closeModal() {
    if (dialogEl && dialogEl.open) {
      dialogEl.close();
    }
  }

  // Fallback light-dismiss for browsers without native `<dialog closedby="any">` (Safari).
  let pressedOutsideDialog = false;
  function isOutsideDialog(e: PointerEvent, el: HTMLDialogElement): boolean {
    const r = el.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  }
  function handleDialogPointerDown(e: PointerEvent) {
    if (!dialogEl || 'closedBy' in HTMLDialogElement.prototype) return;
    pressedOutsideDialog = isOutsideDialog(e, dialogEl);
  }
  function handleDialogPointerUp(e: PointerEvent) {
    if (!dialogEl || 'closedBy' in HTMLDialogElement.prototype) return;
    if (pressedOutsideDialog && isOutsideDialog(e, dialogEl)) {
      dialogEl.close();
    }
    pressedOutsideDialog = false;
  }

  const checkResult = $derived(
    comp?.['@checks']
      ? evaluateChecks(comp['@checks'], surface.dataModel, basePath, itemIndex)
      : { valid: true, errors: [] as string[] },
  );
  const errId = `${uid}-err`;
  const visibleErrors = $derived(touched ? checkResult.errors : []);
</script>

{#if comp && withinBudget && !a11yHidden}
  {@const customRenderer = customRendererFor(kind)}
  {#if customRenderer}
    <div
      class="a2ui-custom-host"
      style={weightStyle}
      aria-label={a11yLabel}
      aria-live={a11yLive}
      use:mountCustom={{
        renderer: customRenderer,
        comp,
        surfaceId: surface.surfaceId,
        disabled,
      }}
    ></div>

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

  {:else if kind === 'Image'}
    {@const href = safeHref(resolveDynamicValue(comp.url, surface.dataModel, basePath, itemIndex))}
    {@const desc = resolveDynamicString(comp.description, surface.dataModel, basePath, itemIndex)}
    {@const rawFit = resolveDynamicString(comp.fit, surface.dataModel, basePath, itemIndex) || 'fill'}
    {@const cssFit = IMAGE_FITS[rawFit] ?? 'fill'}
    {@const variant = resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) || 'mediumFeature'}
    {#if href}
      <img
        class="a2ui-image"
        data-variant={variant}
        src={href}
        alt={desc || a11yLabel || ''}
        style="{weightStyle ?? ''}object-fit:{cssFit};"
        loading="lazy"
      />
    {/if}

  {:else if kind === 'Video'}
    {@const href = safeHref(resolveDynamicValue(comp.url, surface.dataModel, basePath, itemIndex))}
    {@const poster = safeHref(resolveDynamicValue(comp.posterUrl, surface.dataModel, basePath, itemIndex))}
    {#if href}
      <!-- svelte-ignore a11y_media_has_caption -->
      <video class="a2ui-video" src={href} poster={poster ?? undefined} controls preload="metadata" style={weightStyle}></video>
    {/if}

  {:else if kind === 'AudioPlayer'}
    {@const href = safeHref(resolveDynamicValue(comp.url, surface.dataModel, basePath, itemIndex))}
    {@const desc = resolveDynamicString(comp.description, surface.dataModel, basePath, itemIndex)}
    {#if href}
      <div class="a2ui-audio" style={weightStyle}>
        {#if desc}<span class="a2ui-field-label">{desc}</span>{/if}
        <audio src={href} controls preload="metadata"></audio>
      </div>
    {/if}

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

  {:else if kind === 'TextField'}
    {@const label = resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
    {@const placeholder = resolveDynamicString(comp.placeholder, surface.dataModel, basePath, itemIndex)}
    {@const variant = resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) || 'shortText'}
    {@const val = resolveDynamicString(comp.value, surface.dataModel, basePath, itemIndex)}
    {@const inputId = `${uid}-tf`}
    <div class="a2ui-field" style={weightStyle}>
      {#if label}
        <label class="a2ui-field-label" for={inputId}>{label}</label>
      {/if}
      {#if variant === 'longText'}
        <textarea
          id={inputId}
          class="a2ui-input a2ui-textarea"
          value={val}
          {placeholder}
          {disabled}
          aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
          aria-describedby={visibleErrors.length > 0 ? errId : undefined}
          oninput={(e) => writeBoundValue(comp.value, e.currentTarget.value)}
          onblur={() => {
            touched = true;
          }}
        ></textarea>
      {:else}
        <input
          id={inputId}
          class="a2ui-input"
          type={variant === 'obscured' ? 'password' : 'text'}
          inputmode={variant === 'number' ? 'decimal' : undefined}
          value={val}
          {placeholder}
          {disabled}
          aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
          aria-describedby={visibleErrors.length > 0 ? errId : undefined}
          oninput={(e) => {
            writeBoundValue(comp.value, e.currentTarget.value);
          }}
          onblur={() => {
            touched = true;
          }}
        />
      {/if}
      {#if visibleErrors.length > 0}
        <p id={errId} class="a2ui-validation-err" role="alert">{visibleErrors[0]}</p>
      {/if}
    </div>

  {:else if kind === 'CheckBox'}
    {@const label = resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
    {@const checked = Boolean(resolveDynamicValue(comp.value, surface.dataModel, basePath, itemIndex))}
    {@const cbId = `${uid}-cb`}
    <div class="a2ui-checkbox-row" style={weightStyle}>
      <input
        id={cbId}
        aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
        aria-describedby={visibleErrors.length > 0 ? errId : undefined}
        type="checkbox"
        class="a2ui-checkbox"
        {checked}
        {disabled}
        onchange={(e) => {
          touched = true;
          writeBoundValue(comp.value, e.currentTarget.checked);
        }}
      />
      <label class="a2ui-checkbox-label" for={cbId}>{label}</label>
    </div>

    {#if visibleErrors.length > 0}
      <p id={errId} class="a2ui-validation-err" role="alert">{visibleErrors[0]}</p>
    {/if}

  {:else if kind === 'ChoicePicker'}
    {@const label = resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
    {@const variant =
      resolveDynamicString(comp.variant, surface.dataModel, basePath, itemIndex) ||
      'mutuallyExclusive'}
    {@const displayStyle =
      resolveDynamicString(comp.displayStyle, surface.dataModel, basePath, itemIndex) || 'checkbox'}
    {@const filterable = Boolean(comp.filterable)}
    {@const rawOpts = Array.isArray(comp.options) ? comp.options : []}
    {@const rawSelected = resolveDynamicValue(comp.value, surface.dataModel, basePath, itemIndex)}
    {@const selected = Array.isArray(rawSelected) ? rawSelected.map(String) : []}
    {@const needle = pickerFilter.trim().toLowerCase()}
    {@const filteredOpts = rawOpts
      .filter((o): o is Record<string, unknown> => Boolean(o && typeof o === 'object'))
      .map((o) => ({
        label: resolveDynamicString(o.label, surface.dataModel, basePath, itemIndex) || String(o.value ?? ''),
        value: String(o.value ?? ''),
      }))
      .filter((o) => !needle || o.label.toLowerCase().includes(needle) || o.value.toLowerCase().includes(needle))}
    <fieldset
      class="a2ui-fieldset"
      style={weightStyle}
      aria-describedby={visibleErrors.length > 0 ? errId : undefined}
    >
      {#if label}
        <legend class="a2ui-legend">{label}</legend>
      {/if}
      {#if filterable}
        <input
          type="search"
          class="a2ui-input a2ui-picker-search"
          placeholder="Filter options…"
          bind:value={pickerFilter}
          aria-label={label ? `Filter ${label}` : 'Filter options'}
        />
      {/if}
      <div class={displayStyle === 'chips' ? 'a2ui-row' : 'a2ui-choice-list'}>
        {#each filteredOpts as opt, idx (`${opt.value}-${idx}`)}
          {@const isSelected = selected.includes(opt.value)}
          {@const optId = `${uid}-opt-${idx}`}
          <label
            class={displayStyle === 'chips'
              ? `a2ui-choice-chip btn btn-sm ${isSelected ? 'btn-primary' : 'btn-secondary'}`
              : 'a2ui-choice-option'}
            data-selected={isSelected ? 'true' : undefined}
            data-disabled={disabled ? 'true' : undefined}
            for={optId}
          >
            <input
              id={optId}
              type={variant === 'mutuallyExclusive' ? 'radio' : 'checkbox'}
              name={variant === 'mutuallyExclusive' ? `${uid}-radio` : undefined}
              class={displayStyle === 'chips' ? 'sr-only' : 'a2ui-checkbox'}
              aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
              aria-describedby={visibleErrors.length > 0 ? errId : undefined}
              checked={isSelected}
              {disabled}
              onchange={() => {
                touched = true;
                const next =
                  variant === 'mutuallyExclusive'
                    ? [opt.value]
                    : isSelected
                      ? selected.filter((v) => v !== opt.value)
                      : [...selected, opt.value];
                writeBoundValue(comp.value, next);
              }}
            />
            <span class="a2ui-checkbox-label">{opt.label}</span>
          </label>
        {/each}
      </div>
      {#if visibleErrors.length > 0}
        <p id={errId} class="a2ui-validation-err" role="alert">{visibleErrors[0]}</p>
      {/if}
    </fieldset>

  {:else if kind === 'Slider'}
    {@const label = resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
    {@const minV = Number.isFinite(Number(comp.min)) ? Number(comp.min) : 0}
    {@const maxV = Number.isFinite(Number(comp.max)) ? Number(comp.max) : 100}
    {@const stepsCount = comp.steps !== undefined ? Number(comp.steps) : NaN}
    {@const stepV = Number.isFinite(stepsCount) && stepsCount >= 1 ? (maxV - minV) / stepsCount : undefined}
    {@const curV = Number(resolveDynamicValue(comp.value, surface.dataModel, basePath, itemIndex) ?? minV)}
    {@const slId = `${uid}-sl`}
    <div class="a2ui-field" style={weightStyle}>
      <div class="a2ui-slider-header">
        {#if label}<label class="a2ui-field-label" for={slId}>{label}</label>{/if}
        <span class="a2ui-slider-val mono">{Number.isFinite(curV) ? curV : minV}</span>
      </div>
      <input
        id={slId}
        aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
        aria-describedby={visibleErrors.length > 0 ? errId : undefined}
        type="range"
        class="a2ui-range"
        min={minV}
        max={maxV}
        step={stepV}
        value={Number.isFinite(curV) ? curV : minV}
        aria-label={label ? undefined : a11yLabel ?? 'Value'}
        {disabled}
        oninput={(e) => {
          touched = true;
          writeBoundValue(comp.value, Number(e.currentTarget.value));
        }}
      />
      {#if visibleErrors.length > 0}
        <p id={errId} class="a2ui-validation-err" role="alert">{visibleErrors[0]}</p>
      {/if}
    </div>

  {:else if kind === 'DateTimeInput'}
    {@const label = resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
    {@const enableDate = comp.enableDate !== undefined ? Boolean(comp.enableDate) : false}
    {@const enableTime = comp.enableTime !== undefined ? Boolean(comp.enableTime) : false}
    {@const inputType = enableDate && enableTime ? 'datetime-local' : enableTime ? 'time' : 'date'}
    {@const val = resolveDynamicString(comp.value, surface.dataModel, basePath, itemIndex)}
    {@const dtId = `${uid}-dt`}
    <div class="a2ui-field" style={weightStyle}>
      {#if label}<label class="a2ui-field-label" for={dtId}>{label}</label>{/if}
      <input
        id={dtId}
        aria-invalid={visibleErrors.length > 0 ? 'true' : undefined}
        aria-describedby={visibleErrors.length > 0 ? errId : undefined}
        type={inputType}
        class="a2ui-input"
        value={val}
        min={typeof comp.min === 'string' ? comp.min : undefined}
        max={typeof comp.max === 'string' ? comp.max : undefined}
        {disabled}
        oninput={(e) => {
          touched = true;
          writeBoundValue(comp.value, e.currentTarget.value);
        }}
      />
      {#if visibleErrors.length > 0}
        <p id={errId} class="a2ui-validation-err" role="alert">{visibleErrors[0]}</p>
      {/if}
    </div>

  {:else if kind === 'Tabs'}
    {@const tabs = Array.isArray(comp.tabs) ? comp.tabs : []}
    {@const safeIdx = activeTab < tabs.length ? activeTab : 0}
    <div class="a2ui-tabs" style={weightStyle}>
      <div class="a2ui-tablist" role="tablist" aria-label={a11yLabel ?? 'Tabs'}>
        {#each tabs as tab, idx (`tab-${idx}`)}
          {@const title =
            tab && typeof tab === 'object'
              ? resolveDynamicString((tab as Record<string, unknown>).title, surface.dataModel, basePath, itemIndex)
              : `Tab ${idx + 1}`}
          <button
            type="button"
            role="tab"
            id="{uid}-tab-{idx}"
            class="a2ui-tab"
            aria-selected={idx === safeIdx}
            aria-controls={idx === safeIdx ? `${uid}-panel-${idx}` : undefined}
            tabindex={idx === safeIdx ? 0 : -1}
            onkeydown={(event) => {
              const next = {
                ArrowRight: (idx + 1) % tabs.length,
                ArrowLeft: (idx + tabs.length - 1) % tabs.length,
                Home: 0,
                End: tabs.length - 1,
              }[event.key];
              if (next === undefined) return;
              event.preventDefault();
              activeTab = next;
              document.getElementById(`${uid}-tab-${next}`)?.focus();
            }}
            onclick={() => {
              activeTab = idx;
            }}
          >
            {title}
          </button>
        {/each}
      </div>
      {#if tabs[safeIdx] && typeof tabs[safeIdx] === 'object' && typeof (tabs[safeIdx] as Record<string, unknown>).child === 'string'}
        <div
          role="tabpanel"
          id="{uid}-panel-{safeIdx}"
          aria-labelledby="{uid}-tab-{safeIdx}"
          class="a2ui-tabpanel"
        >
          <Self
            {surface}
            componentId={(tabs[safeIdx] as Record<string, unknown>).child as string}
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
        </div>
      {/if}
    </div>

  {:else if kind === 'Modal'}
    {@const triggerId = typeof comp.trigger === 'string' ? comp.trigger : null}
    {@const triggerComp =
      triggerId && Object.prototype.hasOwnProperty.call(surface.components, triggerId)
        ? surface.components[triggerId]
        : undefined}
    <div class="a2ui-modal-wrap" style={weightStyle}>
      {#if triggerComp?.component === 'Button'}
        <button
          type="button"
          class={resolveDynamicString(triggerComp.variant, surface.dataModel, basePath, itemIndex) === 'primary'
            ? 'btn btn-primary btn-sm a2ui-btn'
            : 'btn btn-secondary btn-sm a2ui-btn'}
          {disabled}
          onclick={openModal}
        >
          {#if typeof triggerComp.child === 'string'}
            <Self
              {surface}
              componentId={triggerComp.child}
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
            Open
          {/if}
        </button>
      {:else}
        <button type="button" class="btn btn-secondary btn-sm" {disabled} onclick={openModal}>
          {#if triggerId}
            <Self
              {surface}
              componentId={triggerId}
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
            Open
          {/if}
        </button>
      {/if}
      <dialog
        bind:this={dialogEl}
        class="a2ui-dialog"
        aria-label={a11yLabel ?? 'Details'}
        {...({ closedby: 'any' } as Record<string, string>)}
        onpointerdown={handleDialogPointerDown}
        onpointerup={handleDialogPointerUp}
      >
        <div class="a2ui-dialog-inner">
          <div class="a2ui-dialog-head">
            <button type="button" class="btn btn-ghost btn-sm" onclick={closeModal} aria-label="Close dialog">
              ✕
            </button>
          </div>
          {#if typeof comp.content === 'string'}
            <Self
              {surface}
              componentId={comp.content}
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
      </dialog>
    </div>

  {:else if kind === 'Metric'}
    {@const rawSpark = resolveDynamicValue(comp.sparkline, surface.dataModel, basePath, itemIndex)}
    <A2UIMetric
      label={resolveDynamicString(comp.label, surface.dataModel, basePath, itemIndex)}
      value={resolveDynamicString(comp.value, surface.dataModel, basePath, itemIndex)}
      delta={resolveDynamicString(comp.delta, surface.dataModel, basePath, itemIndex)}
      caption={resolveDynamicString(comp.caption, surface.dataModel, basePath, itemIndex)}
      tone={typeof comp.tone === 'string' ? comp.tone : 'neutral'}
      sparkline={Array.isArray(rawSpark) ? (rawSpark as number[]) : []}
      style={weightStyle}
      ariaLabel={a11yLabel}
    />

  {:else if kind === 'SegmentedBar'}
    {@const rawSegs = resolveDynamicValue(comp.segments, surface.dataModel, basePath, itemIndex)}
    <A2UISegmentedBar
      title={resolveDynamicString(comp.title, surface.dataModel, basePath, itemIndex)}
      segments={Array.isArray(rawSegs) ? (rawSegs as SegmentItem[]) : []}
      total={typeof comp.total === 'number' ? comp.total : undefined}
      unit={typeof comp.unit === 'string' ? comp.unit : ''}
      threshold={typeof comp.threshold === 'number' ? comp.threshold : undefined}
      thresholdLabel={resolveDynamicString(comp.thresholdLabel, surface.dataModel, basePath, itemIndex)}
      showLegend={comp.showLegend !== false}
      style={weightStyle}
      ariaLabel={a11yLabel}
    />

  {:else if kind === 'Table'}
    {@const rawRows = resolveDynamicValue(comp.rows, surface.dataModel, basePath, itemIndex)}
    <A2UITable
      title={resolveDynamicString(comp.title, surface.dataModel, basePath, itemIndex)}
      columns={Array.isArray(comp.columns) ? (comp.columns as TableColumn[]) : []}
      rows={Array.isArray(rawRows) ? (rawRows as Record<string, unknown>[]) : []}
      sortable={comp.sortable !== false}
      defaultSort={comp.defaultSort && typeof comp.defaultSort === 'object'
        ? (comp.defaultSort as { key: string; dir?: 'asc' | 'desc' })
        : undefined}
      searchable={Boolean(comp.searchable)}
      compact={Boolean(comp.compact)}
      maxHeight={typeof comp.maxHeight === 'number' ? comp.maxHeight : undefined}
      style={weightStyle}
      ariaLabel={a11yLabel}
    />

  {:else if kind === 'CodeBlock'}
    <A2UICodeBlock
      code={resolveDynamicString(comp.code, surface.dataModel, basePath, itemIndex)}
      language={typeof comp.language === 'string' ? comp.language : ''}
      filename={resolveDynamicString(comp.filename, surface.dataModel, basePath, itemIndex)}
      maxHeight={typeof comp.maxHeight === 'number' ? comp.maxHeight : undefined}
      {onCopied}
      style={weightStyle}
    />

  {:else if kind === 'Chart'}
    {@const rawData = resolveDynamicValue(comp.data, surface.dataModel, basePath, itemIndex)}
    <A2UILazyHost
      loader={loadA2UIChart}
      label="Loading chart…"
      props={{
        chartType: typeof comp.chartType === 'string' ? comp.chartType : 'bar',
        title: resolveDynamicString(comp.title, surface.dataModel, basePath, itemIndex),
        data: Array.isArray(rawData) ? rawData : [],
        xKey: typeof comp.xKey === 'string' ? comp.xKey : 'x',
        series: Array.isArray(comp.series) ? comp.series : [],
        height: typeof comp.height === 'number' ? comp.height : 240,
        showLegend: typeof comp.showLegend === 'boolean' ? comp.showLegend : undefined,
        showGrid: comp.showGrid !== false,
        valueFormat: typeof comp.valueFormat === 'string' ? comp.valueFormat : 'number',
        xLabel: typeof comp.xLabel === 'string' ? comp.xLabel : '',
        yLabel: typeof comp.yLabel === 'string' ? comp.yLabel : '',
        style: weightStyle,
        ariaLabel: a11yLabel,
      }}
    />

  {:else if kind === 'GeoMap'}
    {@const rawData = resolveDynamicValue(comp.data, surface.dataModel, basePath, itemIndex)}
    <A2UILazyHost
      loader={loadA2UIGeoMap}
      label="Loading map…"
      props={{
        scope: comp.scope === 'world' ? 'world' : 'us-states',
        title: resolveDynamicString(comp.title, surface.dataModel, basePath, itemIndex),
        data: Array.isArray(rawData) ? rawData : [],
        mode: typeof comp.mode === 'string' ? comp.mode : 'sequential',
        categories: Array.isArray(comp.categories) ? comp.categories : [],
        colorRange: Array.isArray(comp.colorRange) ? comp.colorRange : undefined,
        valueLabel: typeof comp.valueLabel === 'string' ? comp.valueLabel : '',
        valueFormat: typeof comp.valueFormat === 'string' ? comp.valueFormat : 'number',
        height: typeof comp.height === 'number' ? comp.height : 300,
        showLegend: comp.showLegend !== false,
        style: weightStyle,
        ariaLabel: a11yLabel,
      }}
    />

  {:else if kind === 'Diagram'}
    <A2UILazyHost
      loader={loadA2UIDiagram}
      label="Rendering diagram…"
      props={{
        source: resolveDynamicString(comp.source, surface.dataModel, basePath, itemIndex),
        title: resolveDynamicString(comp.title, surface.dataModel, basePath, itemIndex),
        caption: resolveDynamicString(comp.caption, surface.dataModel, basePath, itemIndex),
        maxHeight: typeof comp.maxHeight === 'number' ? comp.maxHeight : undefined,
        style: weightStyle,
        ariaLabel: a11yLabel,
      }}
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

  .a2ui-choice-chip:focus-within {
    outline: 2px solid var(--ring);
    outline-offset: 2px;
  }

  .a2ui-choice-chip:has(:disabled) {
    cursor: default;
    color: var(--text-muted);
    background: var(--surface-raised);
  }

  .a2ui-choice-chip .a2ui-checkbox-label { color: inherit; }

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

  .a2ui-image {
    display: block;
    max-inline-size: 100%;
    border-radius: var(--r-md);
  }

  .a2ui-image[data-variant='icon'] {
    inline-size: 1.5rem;
    block-size: 1.5rem;
  }

  .a2ui-image[data-variant='avatar'] {
    inline-size: 2.5rem;
    block-size: 2.5rem;
    border-radius: var(--r-full);
    object-position: center 20%;
  }

  .a2ui-image[data-variant='smallFeature'] {
    inline-size: 7.5rem;
    block-size: 7.5rem;
    object-position: center 20%;
  }

  .a2ui-image[data-variant='mediumFeature'] {
    max-block-size: 12.5rem;
  }

  .a2ui-image[data-variant='largeFeature'] {
    max-block-size: 20rem;
  }

  .a2ui-image[data-variant='header'] {
    inline-size: 100%;
    max-block-size: 14rem;
  }

  .a2ui-video {
    max-inline-size: 100%;
    border-radius: var(--r-md);
  }

  .a2ui-audio {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .a2ui-btn :global(.a2ui-text),
  .a2ui-btn :global(.a2ui-icon) {
    color: inherit;
    font-size: inherit;
  }

  .a2ui-field {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }

  .a2ui-field-label {
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
  }

  .a2ui-legend {
    font-size: var(--text-sm);
    font-weight: 600;
    color: var(--text);
    line-height: 1.4;
    padding: 0;
    margin: 0 0 var(--sp-2);
  }

  .a2ui-input {
    font: inherit;
    font-size: max(0.875rem, 1em);
    padding: var(--sp-1h) var(--sp-2);
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    background: var(--bg);
    color: var(--text);
    inline-size: 100%;
    box-sizing: border-box;
  }

  .a2ui-input:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
  }

  .a2ui-textarea {
    min-block-size: 4.5rem;
    resize: vertical;
  }

  .a2ui-checkbox-row {
    display: flex;
    align-items: flex-start;
    gap: var(--sp-2);
  }

  .a2ui-choice-option {
    display: flex;
    align-items: flex-start;
    gap: var(--sp-2h);
    padding: var(--sp-2h) var(--sp-3);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface);
    cursor: pointer;
    transition:
      border-color var(--dur-1) var(--ease-out),
      background-color var(--dur-1) var(--ease-out);
  }

  .a2ui-choice-option:hover:not([data-disabled='true']) {
    border-color: var(--border);
    background: var(--wash-hover);
  }

  .a2ui-choice-option[data-selected='true'] {
    border-color: var(--accent-border);
    background: var(--accent-surface);
  }

  .a2ui-choice-option[data-selected='true'] .a2ui-checkbox-label {
    font-weight: 500;
  }

  .a2ui-choice-option:focus-within {
    outline: 2px solid var(--ring);
    outline-offset: 1px;
  }

  .a2ui-choice-option[data-disabled='true'] {
    cursor: default;
    opacity: 0.7;
  }

  .a2ui-checkbox {
    accent-color: var(--accent);
    inline-size: 1rem;
    block-size: 1rem;
    flex-shrink: 0;
    margin: 0.15rem 0 0;
  }

  .a2ui-checkbox-label {
    font-size: var(--text-sm);
    line-height: 1.45;
    color: var(--text);
    min-inline-size: 0;
  }

  .a2ui-fieldset {
    border: 0;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    min-inline-size: 0;
  }

  .a2ui-choice-chip {
    position: relative;
  }

  .a2ui-choice-chip .a2ui-checkbox-label {
    color: inherit;
    font-size: inherit;
    line-height: 1.3;
  }

  .a2ui-choice-chip:focus-within {
    outline: 2px solid var(--ring);
    outline-offset: 2px;
  }

  .sr-only {
    position: absolute;
    inline-size: 1px;
    block-size: 1px;
    padding: 0;
    margin: -1px;
    overflow: hidden;
    clip-path: inset(50%);
    white-space: nowrap;
    border: 0;
  }

  .a2ui-choice-list {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .a2ui-picker-search {
    max-inline-size: 18rem;
  }

  .a2ui-slider-header {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: var(--sp-2);
  }

  .a2ui-slider-val {
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .a2ui-range {
    accent-color: var(--accent);
    inline-size: 100%;
  }

  .a2ui-validation-err {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--err-text);
  }

  .a2ui-tabs {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }

  .a2ui-tablist {
    display: inline-flex;
    flex-wrap: wrap;
    align-self: flex-start;
    gap: 2px;
    padding: 3px;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
  }

  .a2ui-tab {
    font: inherit;
    font-size: var(--text-xs);
    font-weight: 500;
    padding: var(--sp-1) var(--sp-2h);
    border: 1px solid transparent;
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text-muted);
    cursor: pointer;
    transition:
      color var(--dur-1) var(--ease-out),
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out);
  }

  .a2ui-tab:hover {
    color: var(--text);
  }

  .a2ui-tab[aria-selected='true'] {
    background: var(--surface);
    border-color: var(--border-faint);
    color: var(--text);
    font-weight: 600;
  }

  .a2ui-tabpanel {
    min-inline-size: 0;
  }

  .a2ui-dialog {
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface);
    color: var(--text);
    padding: var(--sp-4);
    max-inline-size: min(36rem, 92vw);
    inline-size: 100%;
  }

  .a2ui-dialog:modal {
    overscroll-behavior: contain;
  }

  .a2ui-dialog::backdrop {
    background: rgba(0, 0, 0, 0.5);
    overflow: hidden;
    overscroll-behavior: contain;
  }

  .a2ui-dialog-inner {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }

  .a2ui-dialog-head {
    display: flex;
    justify-content: flex-end;
  }
</style>
