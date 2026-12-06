<script lang="ts">
  import type { AraAppStore } from '../lib/appStore.svelte';

  let { store }: { store: AraAppStore } = $props();
  const uid = $props.id();
  const exportable = $derived(store.tiles.filter((tile) => tile.exportable));
  const live = $derived(exportable.filter((tile) => tile.live));
  const canSaveLive = $derived(live.some((tile) => tile.replayable));
  let dialog: HTMLDialogElement;
  let title = $state('');
  let name = $state('');
  let description = $state('');
  let mode = $state<'live' | 'snapshot'>('live');
  let nameEdited = $state(false);
  let reviewedBindings = $state<string | null>(null);
  const bindings = $derived(JSON.stringify(live.map((tile) => [tile.instanceId, tile.toolSummary])));
  const reviewed = $derived(reviewedBindings === bindings);
  let busy = $state(false);
  let conflict = $state(false);
  let error = $state('');
  const liveModule = $derived(mode === 'live' && canSaveLive);

  $effect(() => {
    if (dialog && !dialog.open) dialog.showModal();
  });

  function updateTitle(value: string) {
    title = value;
    if (!nameEdited) {
      const slug = value.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 64);
      if (slug !== name) {
        conflict = false;
        error = '';
        name = slug;
      }
    }
  }

  async function save(overwrite: boolean) {
    if (busy) return;
    if (liveModule && !reviewed) return;
    busy = true;
    conflict = false;
    error = '';
    try {
      const result = await store.saveCanvasAsModule({
        title: title.trim(), name: name.trim(), description: description.trim(),
        liveModule, snapshot: !liveModule, includeData: !liveModule,
        operatorReviewed: liveModule && reviewed, overwrite,
      });
      if (result.ok) dialog.close();
      else {
        conflict = result.conflict ?? false;
        error = conflict ? 'A module with this name already exists.' : result.error || 'Could not save the module.';
      }
    } catch (cause) {
      error = cause instanceof Error ? cause.message : 'Could not save the module.';
    } finally {
      busy = false;
    }
  }
</script>

<dialog bind:this={dialog} class="console-dialog" aria-labelledby={`${uid}-title`}
  onclose={() => { dialog.returnValue = ''; store.saveModuleOpen = false; }}>
  <header class="console-dialog-heading"><h1 id={`${uid}-title`}>Save canvas as module</h1></header>
  <form class="console-fields" onsubmit={(event) => {
    event.preventDefault();
    void save((event.submitter as HTMLButtonElement | null)?.value === 'replace');
  }}>
    <fieldset class="choices" disabled={busy}>
      <legend>Save as</legend>
      <div class="choice">
        <input type="radio" name={`${uid}-mode`} id={`${uid}-live`} checked={liveModule}
          disabled={!canSaveLive} aria-describedby={`${uid}-live-hint`} onchange={() => { mode = 'live'; }} />
        <label for={`${uid}-live`}>
          <strong>Live Module</strong>
          <span id={`${uid}-live-hint`}>{live.length} of {exportable.length} tiles have live bindings.
            {canSaveLive ? 'Retains bindings and loads fresh data when opened.' : 'Requires a Query Recipe or an on-load binding.'}</span>
        </label>
      </div>
      <div class="choice">
        <input type="radio" name={`${uid}-mode`} id={`${uid}-snapshot`} checked={!liveModule}
          onchange={() => { mode = 'snapshot'; }} />
        <label for={`${uid}-snapshot`}><strong>Snapshot</strong><span>Captures the current data in a read-only module.</span></label>
      </div>
    </fieldset>
    {#if exportable.length !== store.tiles.length}
      <small>Plugin tiles and MCP Apps are omitted from saved modules.</small>
    {/if}
    {#if liveModule}
      <section class="binding-review" aria-label="Review live bindings">
        <ul>
          {#each live as tile (tile.instanceId)}
            <li><strong>{tile.title}</strong><span>{tile.toolSummary.join(', ')}</span></li>
          {/each}
        </ul>
        <input id={`${uid}-reviewed`} type="checkbox" checked={reviewed}
          onchange={(event) => { reviewedBindings = event.currentTarget.checked ? bindings : null; }} required disabled={busy} />
        <label for={`${uid}-reviewed`}>I reviewed these bindings</label>
      </section>
    {/if}
    <div class="console-field">
      <label for={`${uid}-name-title`}>Title</label>
      <!-- svelte-ignore a11y_autofocus -->
      <input id={`${uid}-name-title`} value={title} oninput={(event) => updateTitle(event.currentTarget.value)}
        required maxlength="120" autofocus disabled={busy} />
    </div>
    <div class="console-field">
      <label for={`${uid}-name`}>Name</label>
      <input id={`${uid}-name`} bind:value={name} oninput={() => { nameEdited = true; conflict = false; error = ''; }}
        required maxlength="64" pattern="[a-z0-9][a-z0-9\-]*" aria-describedby={`${uid}-name-hint`} disabled={busy} />
      <small id={`${uid}-name-hint`}>Use lowercase letters, numbers, and hyphens.</small>
    </div>
    <div class="console-field">
      <label for={`${uid}-description`}>Description</label>
      <textarea id={`${uid}-description`} rows="2" bind:value={description} disabled={busy}></textarea>
    </div>
    {#if error}<p class="console-error" role="alert">{error}</p>{/if}
    <footer>
      <button type="button" class="console-button" onclick={() => dialog.close()}>Cancel</button>
      <button type="submit" class="console-button primary" disabled={busy}>{busy ? 'Saving…' : 'Save module'}</button>
      {#if conflict}<button type="submit" value="replace" class="console-button" disabled={busy}>Replace existing</button>{/if}
    </footer>
  </form>
</dialog>

<style>
  fieldset { padding: 0; margin: 0; border: 0; min-inline-size: 0; }
  legend { padding: 0; margin-block-end: var(--sp-1); font-size: var(--text-sm); }
  .choices { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--sp-2); }
  .choice, .binding-review { border: 1px solid var(--border); border-radius: var(--r-md); padding: var(--sp-2); }
  .choice { display: flex; align-items: start; gap: var(--sp-2); }
  .choice:has(:checked) { border-color: var(--accent); }
  .choice:has(:disabled) { opacity: .65; }
  .choice label, li { display: grid; gap: var(--sp-1); }
  span, small { color: var(--text-muted); font-size: var(--text-xs); overflow-wrap: anywhere; }
  ul { padding: 0; margin: 0 0 var(--sp-2); list-style: none; display: grid; gap: var(--sp-2); }
  footer { display: flex; flex-wrap: wrap; justify-content: end; gap: var(--sp-2); }
  @container console-dialog (inline-size < 26rem) { .choices { grid-template-columns: 1fr; } }
</style>
