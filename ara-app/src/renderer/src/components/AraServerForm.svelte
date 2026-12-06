<script lang="ts">
  import type { AraAppStore } from '../lib/appStore.svelte';

  let { store }: { store: AraAppStore } = $props();
  const uid = $props.id();
  let name = $state('');
  let label = $state('');
  let url = $state('');
  let token = $state('');
  let clearToken = $state(false);
  let editing = $state(false);
  let error = $state('');
  const existing = $derived(store.status?.environments.find((env) => env.name === name));

  $effect(() => {
    const current = store.status?.environments.find((env) => env.name === store.status?.activeEnv);
    if (current && !editing) {
      name = current.name;
      label = current.label;
      url = current.serverUrl;
      token = '';
      clearToken = false;
    }
  });

  async function submit(event: SubmitEvent) {
    event.preventDefault();
    const result = store.connect(url, token, clearToken, name, label);
    token = '';
    const ok = await result;
    error = ok ? '' : store.notice?.text || 'Could not connect to Ara.';
    if (ok) editing = false;
  }

  function newEnvironment() {
    editing = true;
    name = label = url = token = error = '';
    clearToken = false;
  }
</script>

<div class="console-fields">
  {#if store.status?.environments.length}
    <div class="console-field">
      <label for={`${uid}-active`}>Active environment</label>
      <select id={`${uid}-active`} value={store.status.activeEnv} disabled={store.loading}
        onchange={(event) => { editing = false; token = ''; void store.switchEnvironment(event.currentTarget.value); }}>
        {#each store.status.environments as env (env.name)}<option value={env.name}>{env.label}</option>{/each}
      </select>
    </div>
  {/if}
  <form class="console-fields" onsubmit={submit}>
    <div class="console-field">
      <label for={`${uid}-name`}>Environment name</label>
      <input id={`${uid}-name`} bind:value={name} oninput={() => { editing = true; token = ''; clearToken = false; }}
        required pattern={String.raw`[a-z0-9][a-z0-9_\-]{0,47}`} />
    </div>
    <div class="console-field">
      <label for={`${uid}-label`}>Display name</label>
      <input id={`${uid}-label`} bind:value={label} />
    </div>
    <div class="console-field">
      <label for={`${uid}-url`}>Ara server URL</label>
      <input id={`${uid}-url`} type="url" bind:value={url} spellcheck="false" required />
    </div>
    <div class="console-field">
      <label for={`${uid}-token`}>Bearer token</label>
      <input id={`${uid}-token`} type="password" autocomplete="new-password" bind:value={token}
        placeholder={existing?.hasToken ? '•••• set — leave blank to keep' : ''} disabled={clearToken} />
    </div>
    {#if existing?.hasToken}
      <div>
        <input id={`${uid}-clear`} type="checkbox" bind:checked={clearToken} onchange={() => { if (clearToken) token = ''; }} />
        <label for={`${uid}-clear`}>Clear stored token</label>
      </div>
    {/if}
    {#if error}<p class="console-error" role="alert">{error}</p>{/if}
    <footer>
      <button type="button" class="console-button" disabled={store.loading} onclick={newEnvironment}>New environment</button>
      <button type="submit" class="console-button primary" disabled={store.loading}>Save &amp; Connect</button>
    </footer>
  </form>
</div>

<style>
  footer { display: flex; flex-wrap: wrap; gap: var(--sp-2); justify-content: end; }
</style>
