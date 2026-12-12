<script lang="ts">
  let { prompts, onPick, disabled = false }: {
    prompts: readonly string[];
    onPick: (prompt: string) => void;
    disabled?: boolean;
  } = $props();
</script>

<section class="welcome-stage" aria-label="Getting started">
  <svg class="mark" width="34" height="34" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
    <path d="M8 0C9 6 10 7 16 8 10 9 9 10 8 16 7 10 6 9 0 8 6 7 7 6 8 0Z"/>
  </svg>
  <h2>What’s on your mind?</h2>
  {#if prompts.length}
    <details>
      <summary>
        Suggestions
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="m6 9 6 6 6-6" />
        </svg>
      </summary>
      <div class="starters">
        {#each prompts as prompt}
          <button type="button" {disabled} onclick={() => onPick(prompt)}>{prompt}</button>
        {/each}
      </div>
    </details>
  {/if}
</section>

<style>
  .welcome-stage {
    display: flex;
    flex-direction: column;
    align-items: center;
    inline-size: 100%;
    text-align: center;
    padding-block: var(--sp-3);
  }
  .mark { color: var(--accent-text); }
  h2 {
    font-size: clamp(1.4rem, 7cqi, 2rem);
    letter-spacing: -0.035em;
    font-weight: 550;
    line-height: 1.25;
    margin: var(--sp-4) 0 var(--sp-1);
    text-wrap: balance;
  }
  details { inline-size: min(100%, 28rem); }
  summary, button {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--sp-1);
    font: inherit;
    font-size: var(--text-sm);
    color: var(--text-muted);
    cursor: pointer;
    background: transparent;
    border: none;
    border-radius: var(--r-md);
    min-block-size: 2.75rem;
    padding: var(--sp-2) var(--sp-3);
  }
  summary { margin-inline: auto; inline-size: fit-content; list-style: none; }
  summary::-webkit-details-marker { display: none; }
  details[open] summary svg { rotate: 180deg; }
  .starters { display: grid; grid-template-columns: minmax(0, 1fr); }
  button { overflow-wrap: anywhere; color: var(--text); }
  :is(summary, button):is(:hover, :focus-visible) { background: var(--wash-hover); color: var(--text); }
  @media (max-height: 26rem) {
    .mark { display: none; }
    .welcome-stage { padding-block: 0; }
    h2 { margin-block-start: 0; }
  }
</style>
