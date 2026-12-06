<script lang="ts">
  import {
    badgeToneForValue,
    formatOperationalValue,
    readFieldValue,
    type OperationalFieldFormat,
  } from './operationalFormat';

  export interface RecordViewField {
    key: string;
    label: string;
    format?: OperationalFieldFormat;
  }

  export interface RecordViewSection {
    title: string;
    fields: RecordViewField[];
  }

  interface Props {
    title?: string;
    subtitle?: string;
    status?: string;
    record: Record<string, unknown> | null;
    sections: RecordViewSection[];
    loading?: boolean;
    emptyMessage?: string;
    style?: string;
    ariaLabel?: string;
  }

  let {
    title = '',
    subtitle = '',
    status = '',
    record,
    sections,
    loading = false,
    emptyMessage = 'Select a record to inspect.',
    style,
    ariaLabel,
  }: Props = $props();
</script>

<article class="a2ui-rv" {style} aria-label={ariaLabel ?? (title || 'Record details')} aria-busy={loading ? 'true' : undefined}>
  {#if title || subtitle || status}
    <header class="a2ui-rv-header">
      <div class="a2ui-rv-titles">
        {#if title}
          <h3 class="a2ui-rv-title">{title}</h3>
        {/if}
        {#if subtitle}
          <p class="a2ui-rv-subtitle">{subtitle}</p>
        {/if}
      </div>
      {#if status}
        <span class="a2ui-rv-badge" data-tone={badgeToneForValue(status)}>{status}</span>
      {/if}
    </header>
  {/if}

  {#if loading}
    <div class="a2ui-rv-loading" role="status">Loading record details…</div>
  {:else if !record}
    <p class="a2ui-rv-empty">{emptyMessage}</p>
  {:else}
    <div class="a2ui-rv-sections">
      {#each sections as section (section.title)}
        <section class="a2ui-rv-section">
          <h4 class="a2ui-rv-section-title">{section.title}</h4>
          <dl class="a2ui-rv-list">
            {#each section.fields as field (field.key)}
              {@const raw = readFieldValue(record, field.key)}
              {@const formatted = formatOperationalValue(raw, field.format)}
              <div class="a2ui-rv-item">
                <dt class="a2ui-rv-dt">{field.label}</dt>
                <dd
                  class="a2ui-rv-dd"
                  class:mono={field.format === 'mono'}
                  class:numeric={field.format === 'number' || field.format === 'percent'}
                >
                  {#if field.format === 'badge'}
                    <span class="a2ui-rv-badge" data-tone={badgeToneForValue(raw)}>{formatted}</span>
                  {:else}
                    {formatted}
                  {/if}
                </dd>
              </div>
            {/each}
          </dl>
        </section>
      {/each}
    </div>
  {/if}
</article>

<style>
  .a2ui-rv {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    padding: var(--sp-3h) var(--sp-4);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-lg);
    background: var(--surface-raised);
    min-inline-size: 0;
  }

  .a2ui-rv-header {
    display: flex;
    align-items: flex-start;
    justify-content: space-between;
    gap: var(--sp-2);
    border-block-end: 1px solid var(--border-faint);
    padding-block-end: var(--sp-2h);
  }

  .a2ui-rv-titles {
    display: flex;
    flex-direction: column;
    gap: var(--sp-0h);
    min-inline-size: 0;
  }

  .a2ui-rv-title {
    margin: 0;
    font-size: var(--text-md);
    font-weight: 600;
    color: var(--text);
    overflow-wrap: anywhere;
  }

  .a2ui-rv-subtitle {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--text-muted);
    overflow-wrap: anywhere;
  }

  .a2ui-rv-sections {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }

  .a2ui-rv-section {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .a2ui-rv-section-title {
    margin: 0;
    font-size: var(--text-2xs);
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-muted);
  }

  .a2ui-rv-list {
    margin: 0;
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(100%, 11rem), 1fr));
    gap: var(--sp-2) var(--sp-3);
  }

  .a2ui-rv-item {
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-inline-size: 0;
  }

  .a2ui-rv-dt {
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .a2ui-rv-dd {
    margin: 0;
    font-size: var(--text-sm);
    color: var(--text);
    overflow-wrap: anywhere;
  }

  .mono {
    font-family: var(--font-mono);
    font-size: var(--text-xs);
  }

  .numeric {
    font-variant-numeric: tabular-nums;
  }

  .a2ui-rv-badge {
    display: inline-flex;
    align-items: center;
    padding: 0.1rem var(--sp-2);
    border-radius: var(--r-full);
    font-size: var(--text-2xs);
    font-weight: 600;
    background: var(--surface);
    border: 1px solid var(--border-faint);
    color: var(--text-muted);
    flex-shrink: 0;
  }

  .a2ui-rv-badge[data-tone='ok'] {
    color: var(--ok);
    border-color: color-mix(in srgb, var(--ok) 35%, transparent);
    background: color-mix(in srgb, var(--ok) 12%, transparent);
  }

  .a2ui-rv-badge[data-tone='warn'] {
    color: var(--warn);
    border-color: color-mix(in srgb, var(--warn) 35%, transparent);
    background: color-mix(in srgb, var(--warn) 12%, transparent);
  }

  .a2ui-rv-badge[data-tone='err'] {
    color: var(--err);
    border-color: color-mix(in srgb, var(--err) 35%, transparent);
    background: color-mix(in srgb, var(--err) 12%, transparent);
  }

  .a2ui-rv-badge[data-tone='info'] {
    color: var(--accent);
    border-color: var(--accent-border);
    background: var(--accent-surface);
  }

  .a2ui-rv-loading,
  .a2ui-rv-empty {
    margin: 0;
    padding: var(--sp-3);
    text-align: center;
    font-size: var(--text-xs);
    color: var(--text-muted);
    border: 1px dashed var(--border-faint);
    border-radius: var(--r-md);
  }
</style>
