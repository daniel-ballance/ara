<script lang="ts">
  import type { SettingsProps } from './types';
  import Icon from '../Icon.svelte';
  import type { CustomThemeMeta, WebAssetMeta, SettingsTabId, ThemeChoice } from '../../lib/types';
  import { BUILTIN_PRESETS } from '../../lib/themePresets';
  import type { IconName } from '../../lib/icons';

  interface Props extends Pick<SettingsProps, 'theme' | 'preset' | 'onThemeChange' | 'onPresetChange' | 'onReloadPlugins'> {
    customThemes: CustomThemeMeta[];
    customizationStyles: WebAssetMeta[];
    customizationScripts: WebAssetMeta[];
    customizationErrors: Array<{ source: string; error: string }>;
    extensionsBusyKey: string | null;
    resolvedUntrustedItems: string[];
    selectTab: (id: SettingsTabId) => void;
  }

  let {
    theme,
    preset,
    onThemeChange,
    onPresetChange,
    onReloadPlugins,
    customThemes,
    customizationStyles,
    customizationScripts,
    customizationErrors,
    extensionsBusyKey,
    resolvedUntrustedItems,
    selectTab,
  }: Props = $props();

  const SCHEMES: Array<{ id: ThemeChoice; label: string; icon: IconName }> = [
    { id: 'system', label: 'System', icon: 'monitor' },
    { id: 'light', label: 'Light', icon: 'sun' },
    { id: 'dark', label: 'Dark', icon: 'moon' },
  ];

  function customThemeModes(t: CustomThemeMeta): Array<'light' | 'dark'> {
    if (Array.isArray(t.modes) && t.modes.length > 0) return t.modes;
    return [t.dark ? 'dark' : 'light'];
  }

  function customThemeNote(t: CustomThemeMeta): string {
    const modes = customThemeModes(t);
    if (modes.includes('light') && modes.includes('dark')) return 'Light & dark';
    return modes[0] === 'dark' ? 'Dark only' : 'Light only';
  }

  const allPresets = $derived([
    ...BUILTIN_PRESETS,
    ...customThemes.map((t) => ({
      id: t.id,
      label: t.label,
      note: customThemeNote(t),
    })),
  ]);

  const activeSingleModeTheme = $derived.by(() => {
    const match = customThemes.find((t) => t.id === preset);
    if (!match) return null;
    const modes = customThemeModes(match);
    return modes.length === 1 ? { label: match.label, mode: modes[0] } : null;
  });
</script>

<div class="panel-inner">
  <fieldset class="section fieldset-reset">
    <legend class="field-label">Color scheme</legend>
    <div class="segmented-track">
      {#each SCHEMES as s}
        <label class="segmented-item">
          <input
            type="radio"
            class="visually-hidden"
            name="ara-theme-mode"
            value={s.id}
            checked={theme === s.id}
            onchange={() => onThemeChange(s.id)}
          />
          <Icon name={s.icon} size={14} />
          <span>{s.label}</span>
        </label>
      {/each}
    </div>
    {#if activeSingleModeTheme}
      <p class="hint">
        {activeSingleModeTheme.label} only defines a {activeSingleModeTheme.mode} palette.
      </p>
    {/if}
  </fieldset>

  <fieldset class="section fieldset-reset">
    <legend class="field-label">Theme preset</legend>
    <div class="preset-grid">
      {#each allPresets as p}
        <label class="preset-card" data-preset={p.id}>
          <input
            type="radio"
            class="visually-hidden"
            name="ara-theme-preset"
            value={p.id}
            checked={preset === p.id}
            onchange={() => onPresetChange(p.id)}
          />
          <span class="swatch-preview" aria-hidden="true">
            <span class="swatch-sidebar"></span>
            <span class="swatch-canvas">
              <span class="swatch-dot"></span>
              <span class="swatch-line"></span>
            </span>
          </span>
          <span class="preset-label">{p.label}</span>
          <span class="preset-note">{p.note}</span>
        </label>
      {/each}
    </div>
    {#if activeSingleModeTheme}
      <p class="hint">
        {activeSingleModeTheme.label} only defines a {activeSingleModeTheme.mode} palette.
      </p>
    {/if}
  </fieldset>

  <div class="section">
    <div class="meta-row">
      <span class="field-label">
        Web customizations ({customizationStyles.length + customizationScripts.length})
      </span>
      <button
        type="button"
        class="btn btn-sm"
        disabled={extensionsBusyKey === 'reload'}
        onclick={onReloadPlugins}
      >
        <Icon name="refresh-cw" size={13} />
        <span>Reload</span>
      </button>
    </div>
    {#if customizationStyles.length === 0 && customizationScripts.length === 0}
      <p class="hint">
        No custom CSS or scripts active. Place <code>.css</code> or <code>.js</code> files in
        <code>~/.ara/web/</code> or trusted <code>.ara/web/</code> directories.
      </p>
    {:else}
      <ul class="item-list">
        {#each customizationStyles as asset (asset.id)}
          <li class="item-row">
            <div class="item-main">
              <span class="item-title">{asset.name}</span>
              <span class="item-sub">Stylesheet · {asset.source}</span>
            </div>
            <span class="chip" data-tone="muted">CSS</span>
          </li>
        {/each}
        {#each customizationScripts as asset (asset.id)}
          <li class="item-row">
            <div class="item-main">
              <span class="item-title">{asset.name}</span>
              <span class="item-sub">ESM script · {asset.source}</span>
            </div>
            <span class="chip" data-tone="muted">JS</span>
          </li>
        {/each}
      </ul>
    {/if}
    {#if customizationErrors.length > 0}
      <div class="callout" data-tone="error" role="alert">
        {#each customizationErrors as err}
          <p class="callout-line"><strong>{err.source}:</strong> {err.error}</p>
        {/each}
      </div>
    {/if}
    {#if resolvedUntrustedItems.some((item) => item.includes('.ara/web'))}
      <div class="callout" data-tone="warning">
        <p class="callout-line">
          Workspace <code>.ara/web/</code> customizations are gated until this workspace is trusted.
        </p>
        <button type="button" class="btn btn-sm" onclick={() => selectTab('plugins')}>
          Review workspace trust
        </button>
      </div>
    {/if}
  </div>
</div>

<style>

  .panel-inner {
    padding: var(--sp-4);
    display: flex;
    flex-direction: column;
    gap: var(--sp-5);
  }

  :global(:root[data-keyboard-open='true']) .panel-inner,
  :global(:root[data-vv-pinned='true']) .panel-inner {
    padding: var(--sp-3);
    gap: var(--sp-3);
  }

  .section {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
  }

  .fieldset-reset {
    border: 0;
    padding: 0;
    margin: 0;
  }

  .field-label {
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
    padding: 0;
  }

  .segmented-track {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 2px;
    padding: 3px;
    border-radius: var(--r-md);
    background: var(--wash-hover);
  }

  .segmented-item {
    justify-content: center;
    gap: var(--sp-1h);
    min-block-size: max(var(--h-control-sm), var(--target-size));
    border-radius: var(--r-sm);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
    transition:
      background-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out);
  }

  .segmented-item:has(input:checked) {
    background: var(--surface-raised);
    color: var(--text);
    box-shadow: var(--shadow-float);
  }

  .segmented-item:has(input:focus-visible) {
    outline: 2px solid var(--ring);
    outline-offset: 1px;
  }

  .segmented-item:active {
    background: var(--wash-press);
  }

  .preset-grid {
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: var(--sp-2);
  }

  .preset-card {
    --text: var(--ink);
    --text-muted: color-mix(in oklab, var(--ink) 74%, var(--canvas));
    --border: color-mix(in oklab, var(--ink) 14%, transparent);
    --border-faint: color-mix(in oklab, var(--ink) 8%, transparent);
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--sp-1);
    padding: var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--canvas);
    color: var(--text);
    cursor: pointer;
    transition:
      border-color var(--dur-1) var(--ease-out),
      scale var(--dur-1) var(--ease-out);
  }

  @media (hover: hover) {
    .preset-card:hover {
      border-color: var(--border-strong);
    }
  }

  .preset-card:active {
    scale: 0.98;
  }

  .preset-card:has(input:checked) {
    outline: 2px solid var(--ring);
    outline-offset: -1px;
    border-color: transparent;
  }

  .swatch-preview {
    inline-size: 100%;
    block-size: 2.5rem;
    border-radius: var(--r-sm);
    border: 1px solid var(--border);
    overflow: hidden;
    display: grid;
    grid-template-columns: 30% 1fr;
  }

  .swatch-sidebar {
    background: var(--sidebar);
    border-inline-end: 1px solid var(--border-faint);
  }

  .swatch-canvas {
    background: var(--canvas);
    padding: 6px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }

  .swatch-dot {
    inline-size: 8px;
    block-size: 8px;
    border-radius: var(--r-full);
    background: var(--accent);
  }

  .swatch-line {
    inline-size: 72%;
    block-size: 4px;
    border-radius: var(--r-full);
    background: var(--ink);
    opacity: 0.35;
  }

  .preset-label {
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text);
  }

  .preset-note {
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .hint {
    margin: 0;
    font-size: var(--text-2xs);
    color: var(--text-muted);
  }

  .meta-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
  }

  .callout {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: var(--sp-1h);
    padding: var(--sp-2h) var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    font-size: var(--text-xs);
  }

  .callout[data-tone='error'] {
    border-color: color-mix(in oklab, var(--err) 45%, var(--border));
    background: color-mix(in oklab, var(--err) 8%, var(--surface-raised));
  }

  .callout[data-tone='warning'] {
    border-color: color-mix(in oklab, var(--warn) 45%, var(--border));
    background: color-mix(in oklab, var(--warn) 8%, var(--surface-raised));
  }

  .callout-line {
    margin: 0;
    word-break: break-word;
  }

  .item-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    overflow: hidden;
  }

  .item-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-3);
    padding: var(--sp-2h) var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
    font-size: var(--text-xs);
  }

  .item-row:last-child {
    border-block-end: 0;
  }

  .item-main {
    display: flex;
    flex-direction: column;
    gap: 2px;
    min-inline-size: 0;
    flex: 1;
  }

  .item-title {
    font-weight: 600;
    color: var(--text);
  }

  .item-sub {
    font-size: var(--text-2xs);
    color: var(--text-muted);
    word-break: break-word;
  }
</style>
