<script lang="ts">
  import Horizon from './Horizon.svelte';

  let { title, branch, prompts, onPick, disabled = false, compact = false }: {
    title: string;
    branch?: string | null;
    prompts: readonly string[];
    onPick: (prompt: string) => void;
    disabled?: boolean;
    compact?: boolean;
  } = $props();
</script>

<section class="welcome-stage" class:compact aria-label="Getting started">
  <div class="scene">
    <Horizon />
    <div class="caption">
      <span class="brand">
        <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
          <path d="M8 0C9 6 10 7 16 8 10 9 9 10 8 16 7 10 6 9 0 8 6 7 7 6 8 0Z"/>
        </svg>
        Ara
      </span>
      <h2 {title}>{title}</h2>
      {#if branch}<code title={branch}>{branch}</code>{/if}
    </div>
  </div>
  <div class="starters" class:trio={prompts.length === 3}>
    {#each prompts as prompt}
      <button type="button" {disabled} onclick={() => onPick(prompt)}>
        <span>{prompt}</span>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M5 19 19 5M6 5h13v13"/>
        </svg>
      </button>
    {/each}
  </div>
</section>

<style>
  .welcome-stage {
    container: welcome / inline-size;
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: var(--sp-3);
    inline-size: 100%;
    min-inline-size: 0;
  }

  .scene {
    position: relative;
    isolation: isolate;
    overflow: hidden;
    border-radius: var(--r-xl);
    background: #171c39;
    color: #fff;
  }

  .caption {
    position: relative;
    display: flex;
    flex-direction: column;
    justify-content: center;
    min-block-size: clamp(7rem, 22cqi, 10rem);
    padding: var(--sp-4) 36% var(--sp-4) clamp(1.125rem, 5cqi, 2.25rem);
    background: linear-gradient(90deg, #151a38 0%, #181d40df 30%, #1b20459e 56%, transparent 78%);
  }

  .brand {
    display: flex;
    align-items: center;
    gap: var(--sp-1h);
    font-weight: 600;
    color: #ced6ff;
    font-size: var(--text-base);
  }

  h2, code {
    margin: var(--sp-1) 0 0;
    white-space: nowrap;
    text-overflow: ellipsis;
    overflow: hidden;
  }

  h2 { color: inherit; font: 600 clamp(1.38rem, 5cqi, 2rem)/1.2 var(--font-sans); letter-spacing: -.035em; }
  code { color: #e1e5ff; font: var(--text-sm)/1.5 var(--font-mono); }

  .starters { display: grid; gap: var(--sp-2); grid-template-columns: minmax(0, 1fr); }
  @container welcome (width >= 32rem) {
    .starters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .starters.trio { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  }

  button {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-3) var(--sp-3h);
    min-block-size: max(2.9rem, var(--target-size));
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface);
    color: var(--text);
    font: 500 var(--text-base)/1.4 var(--font-sans);
    text-align: start;
    cursor: pointer;
    overflow-wrap: anywhere;
    transition: background var(--dur-1), border-color var(--dur-1);
  }
  button svg { flex: none; color: var(--icon-muted); }
  button:is(:hover, :focus-visible):enabled { border-color: var(--accent-border); background: var(--accent-surface); }
  button:is(:hover, :focus-visible):enabled svg { color: var(--accent-text); }
  button:active:enabled { background: var(--wash-press); }
  @media (prefers-reduced-motion: no-preference) and (hover: hover) {
    button svg { transition: translate var(--dur-2) var(--ease-out); }
    button:hover:enabled svg { translate: 2px -2px; }
  }
  .compact .scene { display: none; }
  @container welcome (width < 32rem) {
    .compact .starters { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .compact .starters.trio button:last-child { grid-column: 1 / -1; }
    .compact button { padding: var(--sp-2); font-size: var(--text-sm); }
    .compact button svg { display: none; }
  }
  @media (max-height: 32rem) {
    .scene { display: none; }
  }
</style>
