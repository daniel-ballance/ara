<script lang="ts">
  import { safeMarkdown } from '../lib/markdown';
  import type { A2UIComponent } from '../lib/types';

  interface Props {
    surfaceId: string;
    title: string | null;
    components: A2UIComponent[];
    raw: Record<string, unknown>;
    disabled?: boolean;
    onAction: (
      surfaceId: string,
      actionId: string,
      label: string,
      payload: Record<string, unknown>,
    ) => void;
  }

  let { surfaceId, title, components, raw, disabled = false, onAction }: Props = $props();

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
</script>

{#snippet renderComp(comp: A2UIComponent, idx: number)}
  {@const kind = kindOf(comp)}

  {#if kind === 'heading' || kind === 'title'}
    <p class="a2ui-heading">{String(comp.text ?? comp.label ?? '')}</p>
  {:else if kind === 'markdown' || kind === 'md'}
    <div class="markdown-body" use:safeMarkdown={String(comp.text ?? comp.content ?? '')}></div>
  {:else if kind === 'text' || kind === 'paragraph'}
    <p class="a2ui-text">{String(comp.text ?? comp.content ?? '')}</p>
  {:else if kind === 'callout' || kind === 'badge' || kind === 'banner'}
    <div class="a2ui-callout" data-level={String(comp.level ?? 'info').toLowerCase()}>
      {String(comp.text ?? comp.message ?? '')}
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
            <span class="check-glyph" aria-hidden="true">
              {status === 'error' ? '✗' : done ? '✓' : status === 'running' ? '⋯' : '○'}
            </span>
            <span>{String(item.label ?? item.text ?? '')}</span>
          </li>
        {:else}
          <li>
            <span class="check-glyph" aria-hidden="true">○</span>
            <span>{String(entry)}</span>
          </li>
        {/if}
      {/each}
    </ul>
  {:else if kind === 'key_value'}
    <dl class="a2ui-kv">
      {#each kvEntries(comp) as [k, v]}
        <dt>{k}</dt>
        <dd>{v}</dd>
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
    {@const actionId = String(comp.actionId ?? comp.action ?? `action-${idx}`)}
    <button
      type="button"
      class="btn"
      {disabled}
      onclick={() => onAction(surfaceId, actionId, label, asRecord(comp.payload))}
    >
      {label}
    </button>
  {:else if kind === 'choice'}
    <div class="a2ui-choice">
      {#if comp.prompt || comp.label}
        <p class="a2ui-heading">{String(comp.prompt ?? comp.label)}</p>
      {/if}
      <div class="a2ui-row">
        {#each Array.isArray(comp.options) ? comp.options : [] as opt, optIdx}
          {@const optObj = opt && typeof opt === 'object' ? (opt as Record<string, unknown>) : null}
          {@const label = optObj ? String(optObj.label ?? optObj.value ?? `Option ${optIdx + 1}`) : String(opt)}
          {@const actionId = optObj ? String(optObj.value ?? optObj.actionId ?? label) : label}
          <button
            type="button"
            class="btn"
            {disabled}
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
        {@render renderComp(child, childIdx)}
      {/each}
    </div>
  {:else if kind === 'row'}
    <div class="a2ui-row">
      {#each nestedComponents(comp) as child, childIdx}
        {@render renderComp(child, childIdx)}
      {/each}
    </div>
  {:else}
    <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
    <pre class="code-scroll" role="region" aria-label="A2UI payload" tabindex="0"><code>{JSON.stringify(comp, null, 2)}</code></pre>
  {/if}
{/snippet}

<section class="a2ui-surface" aria-label={title || 'Interactive panel'}>
  {#if title}
    <h2 class="a2ui-title">{title}</h2>
  {/if}
  {#if components.length > 0}
    <div class="a2ui-column">
      {#each components as comp, idx}
        {@render renderComp(comp, idx)}
      {/each}
    </div>
  {:else}
    <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
    <pre class="code-scroll" role="region" aria-label="A2UI surface JSON" tabindex="0"><code>{JSON.stringify(raw, null, 2)}</code></pre>
  {/if}
</section>

<style>
  .a2ui-surface {
    border: 1px solid var(--border);
    border-inline-start: 3px solid var(--accent);
    border-radius: var(--radius-md);
    background: var(--surface);
    padding: 0.85rem 1rem;
    display: flex;
    flex-direction: column;
    gap: 0.65rem;
  }

  .a2ui-title {
    font-size: 0.96rem;
    font-weight: 650;
  }

  .a2ui-heading {
    margin: 0;
    font-weight: 600;
    font-size: 0.9rem;
  }

  .a2ui-text {
    margin: 0;
  }

  .a2ui-column {
    display: flex;
    flex-direction: column;
    gap: 0.55rem;
  }

  .a2ui-row {
    display: flex;
    flex-wrap: wrap;
    gap: 0.45rem;
    align-items: center;
  }

  .a2ui-subcard {
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    padding: 0.7rem 0.8rem;
    background: var(--bg-subtle);
    display: flex;
    flex-direction: column;
    gap: 0.5rem;
  }

  .a2ui-callout {
    padding: 0.55rem 0.75rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--bg-subtle);
    font-size: 0.875rem;
  }

  .a2ui-callout[data-level='warning'] {
    background: var(--warning-soft);
    color: var(--warning);
  }

  .a2ui-callout[data-level='error'] {
    background: var(--danger-soft);
    color: var(--danger);
  }

  .a2ui-callout[data-level='success'] {
    background: var(--success-soft);
    color: var(--success);
  }

  .a2ui-progress {
    display: flex;
    flex-direction: column;
    gap: 0.25rem;
  }

  .a2ui-progress-header {
    display: flex;
    justify-content: space-between;
    font-size: 0.84rem;
  }

  .a2ui-progress progress {
    inline-size: 100%;
    block-size: 0.55rem;
    accent-color: var(--accent);
  }

  .a2ui-muted {
    color: var(--fg-muted);
    font-variant-numeric: tabular-nums;
  }

  .a2ui-checklist {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
  }

  .a2ui-checklist li {
    display: flex;
    align-items: baseline;
    gap: 0.5rem;
    font-size: 0.89rem;
  }

  .a2ui-checklist li[data-state='done'] .check-glyph {
    color: var(--success);
  }

  .a2ui-checklist li[data-state='error'] .check-glyph {
    color: var(--danger);
  }

  .a2ui-checklist li[data-state='running'] .check-glyph {
    color: var(--accent);
  }

  .a2ui-kv {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    gap: 0.3rem 1rem;
    margin: 0;
    font-size: 0.88rem;
  }

  .a2ui-kv dt {
    color: var(--fg-muted);
    font-weight: 500;
  }

  .a2ui-kv dd {
    margin: 0;
  }

  .a2ui-table-wrap {
    overflow-x: auto;
    max-inline-size: 100%;
  }

  .a2ui-table-wrap table {
    border-collapse: collapse;
    inline-size: 100%;
    font-size: 0.85rem;
  }

  .a2ui-table-wrap th,
  .a2ui-table-wrap td {
    padding: 0.4rem 0.65rem;
    border-block-end: 1px solid var(--border);
    text-align: start;
  }

  .a2ui-table-wrap th {
    color: var(--fg-muted);
    font-weight: 600;
  }

  .a2ui-choice {
    display: flex;
    flex-direction: column;
    gap: 0.45rem;
  }
</style>
