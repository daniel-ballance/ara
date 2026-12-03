<script lang="ts">
  import type { CustomA2UIRenderer, CustomRendererCleanup } from '../lib/customizations.svelte';
  import { safeMarkdown } from '../lib/markdown';
  import type { A2UIComponent, SurfaceInteraction } from '../lib/types';
  import Icon from './Icon.svelte';

  interface Props {
    surfaceId: string;
    instanceId?: string | null;
    title: string | null;
    components: A2UIComponent[];
    raw: Record<string, unknown>;
    disabled?: boolean;
    stale?: boolean;
    embedded?: boolean;
    compact?: boolean;
    lastInteraction?: SurfaceInteraction | null;
    getCustomRenderer?: (kind: string) => CustomA2UIRenderer | undefined;
    customVersion?: number;
    onAction: (
      surfaceId: string,
      actionId: string,
      label: string,
      payload: Record<string, unknown>,
    ) => void;
    onPin?: () => void;
    onCopied?: (msg: string) => void;
  }

  let {
    surfaceId,
    instanceId = null,
    title,
    components,
    raw,
    disabled = false,
    stale = false,
    embedded = false,
    compact = false,
    lastInteraction = null,
    getCustomRenderer,
    customVersion = 0,
    onAction,
    onPin,
    onCopied,
  }: Props = $props();

  // Only disable controls when explicitly stale (expired extension) or legacy non-instance busy lock.
  const buttonsDisabled = $derived(stale || (!instanceId && disabled && !surfaceId.includes(':')));

  function customRendererFor(kind: string): CustomA2UIRenderer | undefined {
    void customVersion;
    if (!getCustomRenderer || kind === 'button' || kind === 'action') return undefined;
    return getCustomRenderer(kind);
  }

  interface MountCustomParams {
    renderer: CustomA2UIRenderer;
    comp: A2UIComponent;
    surfaceId: string;
    disabled: boolean;
    onAction: Props['onAction'];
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

    function renderFallback(err: unknown, comp: A2UIComponent) {
      node.textContent = '';
      const msg = document.createElement('p');
      msg.className = 'a2ui-custom-error';
      msg.textContent = `Custom renderer failed: ${err instanceof Error ? err.message : String(err)}`;
      const pre = document.createElement('pre');
      pre.className = 'code-scroll';
      pre.textContent = JSON.stringify(comp, null, 2);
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
          onAction: (actionId, label, payload) =>
            params.onAction(params.surfaceId, actionId, label, payload ?? {}),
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

  function kindOf(comp: A2UIComponent): string {
    return String(comp.type ?? comp.component ?? '').toLowerCase();
  }

  function asRecord(val: unknown): Record<string, unknown> {
    return val && typeof val === 'object' && !Array.isArray(val)
      ? (val as Record<string, unknown>)
      : {};
  }

  function kvEntries(comp: A2UIComponent): Array<[string, string]> {
    const items = comp.items ?? comp.entries;
    if (Array.isArray(items)) {
      return items
        .filter((it): it is Record<string, unknown> => Boolean(it && typeof it === 'object'))
        .map((it) => [String(it.key ?? ''), String(it.value ?? '')]);
    }
    if (items && typeof items === 'object') {
      return Object.entries(items as Record<string, unknown>).map(([k, v]) => [k, String(v ?? '')]);
    }
    return [];
  }

  function nestedComponents(comp: A2UIComponent): A2UIComponent[] {
    const list = comp.children ?? comp.components;
    if (!Array.isArray(list)) return [];
    return list.filter((it): it is A2UIComponent => Boolean(it && typeof it === 'object'));
  }

  function progressMetrics(comp: A2UIComponent) {
    const value = Number(comp.value ?? 0) || 0;
    const total = Math.max(Number(comp.total ?? 100) || 100, 1e-9);
    const pct = Math.max(0, Math.min(100, Math.round((value / total) * 100)));
    const text =
      Number.isInteger(value) && Number.isInteger(total) ? `${value}/${total}` : `${pct}%`;
    return { value, total, pct, text };
  }

  function calloutIcon(level: string) {
    if (level === 'warning') return 'triangle-alert' as const;
    if (level === 'error') return 'circle-x' as const;
    if (level === 'success') return 'circle-check' as const;
    return 'info' as const;
  }
</script>

{#snippet renderComp(comp: A2UIComponent, idx: number, isFirstAction: boolean)}
  {@const kind = kindOf(comp)}

  {#if kind === 'heading' || kind === 'title'}
    <p class="a2ui-heading">{String(comp.text ?? comp.label ?? '')}</p>
  {:else if kind === 'markdown' || kind === 'md'}
    <div
      class="markdown-body"
      use:safeMarkdown={{ text: String(comp.text ?? comp.content ?? ''), done: true, onCopied }}
    ></div>
  {:else if kind === 'text' || kind === 'paragraph'}
    <p class="a2ui-text">{String(comp.text ?? comp.content ?? '')}</p>
  {:else if kind === 'callout' || kind === 'badge' || kind === 'banner'}
    {@const lvl = String(comp.level ?? 'info').toLowerCase()}
    <div class="a2ui-callout" data-level={lvl}>
      <span class="callout-icon" data-level={lvl}>
        <Icon name={calloutIcon(lvl)} size={14} />
      </span>
      <span>{String(comp.text ?? comp.message ?? '')}</span>
    </div>
  {:else if kind === 'progress'}
    {@const m = progressMetrics(comp)}
    <div class="a2ui-progress">
      <div class="a2ui-progress-header">
        <span>{String(comp.label ?? 'Progress')}</span>
        <span class="a2ui-muted">{m.text}</span>
      </div>
      <progress value={m.value} max={m.total}>{m.pct}%</progress>
    </div>
  {:else if kind === 'checklist'}
    <ul class="a2ui-checklist">
      {#each Array.isArray(comp.items) ? comp.items : [] as entry}
        {#if entry && typeof entry === 'object'}
          {@const item = entry as Record<string, unknown>}
          {@const status = String(item.status ?? '').toLowerCase()}
          {@const done = Boolean(item.done || item.checked || status === 'done')}
          <li data-state={status || (done ? 'done' : 'pending')}>
            <span class="check-glyph">
              {#if status === 'error'}
                <Icon name="circle-x" size={14} />
              {:else if done}
                <Icon name="circle-check" size={14} />
              {:else if status === 'running'}
                <Icon name="loader-circle" size={14} class="spin" />
              {:else}
                <Icon name="circle" size={14} />
              {/if}
            </span>
            <span class="check-label">{String(item.label ?? item.text ?? '')}</span>
          </li>
        {:else}
          <li>
            <span class="check-glyph"><Icon name="circle" size={14} /></span>
            <span class="check-label">{String(entry)}</span>
          </li>
        {/if}
      {/each}
    </ul>
  {:else if kind === 'key_value'}
    <dl class="a2ui-kv">
      {#each kvEntries(comp) as [k, v]}
        <div class="a2ui-kv-row">
          <dt>{k}</dt>
          <dd>{v}</dd>
        </div>
      {/each}
    </dl>
  {:else if kind === 'table'}
    {@const cols = Array.isArray(comp.columns) ? comp.columns.map(String) : []}
    {@const rows = Array.isArray(comp.rows) ? comp.rows : []}
    <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
    <div class="a2ui-table-wrap" role="region" aria-label={title || 'Data table'} tabindex="0">
      <table>
        {#if cols.length > 0}
          <thead>
            <tr>
              {#each cols as col}
                <th scope="col">{col}</th>
              {/each}
            </tr>
          </thead>
        {/if}
        <tbody>
          {#each rows as row}
            <tr>
              {#if Array.isArray(row)}
                {#each row as cell}
                  <td>{String(cell ?? '')}</td>
                {/each}
              {:else if row && typeof row === 'object'}
                {#each cols as col}
                  <td>{String((row as Record<string, unknown>)[col] ?? '')}</td>
                {/each}
              {/if}
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {:else if kind === 'button' || kind === 'action'}
    {@const label = String(comp.label ?? comp.text ?? 'Run')}
    {@const actionId = String(comp.actionId ?? comp.action_id ?? comp.action ?? `action-${idx}`)}
    <button
      type="button"
      class="btn btn-sm {isFirstAction ? 'btn-primary' : ''}"
      disabled={buttonsDisabled}
      onclick={() => onAction(surfaceId, actionId, label, asRecord(comp.payload))}
    >
      {label}
    </button>
  {:else if kind === 'choice'}
    {@const choiceActionId = comp.actionId ?? comp.action_id}
    <div class="a2ui-choice">
      {#if comp.prompt || comp.label}
        <p class="a2ui-heading">{String(comp.prompt ?? comp.label)}</p>
      {/if}
      <div class="a2ui-row">
        {#each Array.isArray(comp.options) ? comp.options : [] as opt, optIdx}
          {@const optObj = opt && typeof opt === 'object' ? (opt as Record<string, unknown>) : null}
          {@const label = optObj ? String(optObj.label ?? optObj.value ?? `Option ${optIdx + 1}`) : String(opt)}
          {@const actionId = String(choiceActionId ?? (optObj ? (optObj.actionId ?? optObj.action_id ?? optObj.value ?? label) : label))}
          <button
            type="button"
            class="btn btn-sm {optIdx === 0 ? 'btn-primary' : ''}"
            disabled={buttonsDisabled}
            onclick={() => onAction(surfaceId, actionId, label, optObj ?? { value: label })}
          >
            {label}
          </button>
        {/each}
      </div>
    </div>
  {:else if kind === 'card' || kind === 'column'}
    <div class={kind === 'card' ? 'a2ui-subcard' : 'a2ui-column'}>
      {#if comp.title}
        <p class="a2ui-heading">{String(comp.title)}</p>
      {/if}
      {#each nestedComponents(comp) as child, childIdx}
        {@render renderComp(child, childIdx, childIdx === 0)}
      {/each}
    </div>
  {:else if kind === 'row'}
    <div class="a2ui-row">
      {#each nestedComponents(comp) as child, childIdx}
        {@render renderComp(child, childIdx, childIdx === 0)}
      {/each}
    </div>
  {:else if customRendererFor(kind)}
    {@const customFn = customRendererFor(kind)!}
    <div
      class="a2ui-custom"
      use:mountCustom={{
        renderer: customFn,
        comp,
        surfaceId,
        disabled: buttonsDisabled,
        onAction,
      }}
    ></div>
  {:else}
    <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
    <pre class="code-scroll" role="region" aria-label="A2UI payload" tabindex="0"><code>{JSON.stringify(comp, null, 2)}</code></pre>
  {/if}
{/snippet}

<section
  class="a2ui-surface"
  class:embedded
  class:compact
  data-timeline-row-kind={embedded ? undefined : 'surface'}
  data-stale={stale || undefined}
  aria-label={title || 'Interactive panel'}
>
  {#if !embedded}
    <div class="a2ui-header">
      <span class="a2ui-header-icon">
        <Icon name="layout-dashboard" size={14} />
      </span>
      <h2 class="a2ui-title">{title || 'Workspace panel'}</h2>
      {#if stale}
        <span class="a2ui-stale-pill">Expired</span>
      {/if}
      {#if onPin}
        <button
          type="button"
          class="a2ui-pin-btn"
          onclick={onPin}
          title="Pin to Canvas"
          aria-label="Pin {title || surfaceId} to Canvas"
        >
          <Icon name="pin" size={12} />
          <span>Pin to Canvas</span>
        </button>
      {/if}
    </div>
  {/if}

  <div class="a2ui-body">
    {#if components.length > 0}
      <div class="a2ui-column">
        {#each components as comp, idx (`${comp.id ?? 'i'}-${idx}`)}
          {@render renderComp(comp, idx, idx === 0)}
        {/each}
      </div>
    {:else}
      <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
      <pre class="code-scroll" role="region" aria-label="A2UI surface JSON" tabindex="0"><code>{JSON.stringify(raw, null, 2)}</code></pre>
    {/if}
  </div>

  {#if lastInteraction}
    <div class="a2ui-interaction-strip" data-status={lastInteraction.status}>
      <Icon
        name={lastInteraction.status === 'expired' ? 'triangle-alert' : 'check'}
        size={12}
      />
      <span>
        {#if lastInteraction.status === 'queued'}
          Queued steer: {lastInteraction.label || lastInteraction.actionId}
        {:else if lastInteraction.status === 'completed'}
          Done: {lastInteraction.label || lastInteraction.actionId}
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

  .a2ui-body {
    padding: var(--sp-3) var(--sp-4) var(--sp-4);
  }

  .a2ui-heading {
    margin: 0;
    font-weight: 600;
    font-size: var(--text-sm);
  }

  .a2ui-text {
    margin: 0;
    font-size: var(--text-sm);
  }

  .a2ui-column {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }

  .a2ui-row {
    display: flex;
    flex-wrap: wrap;
    gap: var(--sp-2);
    align-items: center;
  }

  .a2ui-subcard {
    border-radius: var(--r-md);
    padding: var(--sp-3);
    background: var(--wash-hover);
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .a2ui-callout {
    display: flex;
    align-items: flex-start;
    gap: var(--sp-2);
    padding: var(--sp-2) var(--sp-3);
    border-radius: var(--r-md);
    background: var(--accent-surface);
    color: var(--text);
    font-size: var(--text-sm);
  }

  .a2ui-callout[data-level='warning'] {
    background: var(--warning-surface);
  }

  .a2ui-callout[data-level='error'] {
    background: var(--error-surface);
  }

  .a2ui-callout[data-level='success'] {
    background: var(--ok-surface);
  }

  .callout-icon {
    display: grid;
    place-items: center;
    margin-block-start: 2px;
    color: var(--accent-text);
  }

  .callout-icon[data-level='warning'] {
    color: var(--warn-text);
  }

  .callout-icon[data-level='error'] {
    color: var(--err-text);
  }

  .callout-icon[data-level='success'] {
    color: var(--ok-text);
  }

  .a2ui-progress {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .a2ui-progress-header {
    display: flex;
    justify-content: space-between;
    font-size: var(--text-xs);
  }

  .a2ui-progress progress {
    appearance: none;
    inline-size: 100%;
    block-size: 4px;
    border: 0;
    border-radius: var(--r-full);
    background: var(--wash-press);
    overflow: hidden;
  }

  .a2ui-progress progress::-webkit-progress-bar {
    background: transparent;
  }

  .a2ui-progress progress::-webkit-progress-value {
    background: var(--accent);
    border-radius: var(--r-full);
  }

  .a2ui-progress progress::-moz-progress-bar {
    background: var(--accent);
    border-radius: var(--r-full);
  }

  .a2ui-muted {
    color: var(--text-muted);
  }

  .a2ui-checklist {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .a2ui-checklist li {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    font-size: var(--text-sm);
  }

  .check-glyph {
    display: grid;
    place-items: center;
    color: var(--text-faint);
  }

  .a2ui-checklist li[data-state='done'] .check-glyph {
    color: var(--ok);
  }

  .a2ui-checklist li[data-state='done'] .check-label {
    color: var(--text-muted);
  }

  .a2ui-checklist li[data-state='error'] .check-glyph {
    color: var(--err);
  }

  .a2ui-checklist li[data-state='running'] .check-glyph {
    color: var(--accent);
  }

  .a2ui-kv {
    margin: 0;
    display: flex;
    flex-direction: column;
  }

  .a2ui-kv-row {
    display: grid;
    grid-template-columns: minmax(5.5rem, auto) minmax(0, 1fr);
    gap: var(--sp-3);
    padding-block: var(--sp-1h);
    border-block-end: 1px solid var(--border-faint);
    align-items: baseline;
  }

  .a2ui-kv-row:last-child {
    border-block-end: 0;
  }

  .a2ui-kv dt {
    color: var(--text-muted);
    font-size: var(--text-xs);
    font-weight: 500;
  }

  .a2ui-kv dd {
    margin: 0;
    font-size: var(--text-sm);
  }

  .a2ui-table-wrap {
    overflow-x: auto;
    max-inline-size: 100%;
  }

  .a2ui-table-wrap table {
    border-collapse: collapse;
    inline-size: 100%;
    font-size: var(--text-sm);
  }

  .a2ui-table-wrap th,
  .a2ui-table-wrap td {
    padding: var(--sp-1h) var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
    text-align: start;
  }

  .a2ui-table-wrap th {
    color: var(--text-muted);
    font-size: var(--text-xs);
    font-weight: 500;
  }

  .a2ui-table-wrap tbody tr:hover {
    background: var(--wash-hover);
  }

  .a2ui-choice {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }
</style>
