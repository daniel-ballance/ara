<script lang="ts">
  import { onDestroy } from 'svelte';
  import type { McpSecretChanges, McpServerSummary, McpServerUpsert } from '../../../shared/ipc';
  import type { McpConnectionsStore } from '../lib/mcpConnections.svelte';

  type Row = { name: string; value: string; clear: boolean };
  type Auth = 'none' | 'bearer' | 'headers';

  let { store, server = null, sessionMemory = false, onBack }: {
    store: McpConnectionsStore; server?: McpServerSummary | null; sessionMemory?: boolean; onBack: () => void;
  } = $props();
  const uid = $props.id();

  const row = (name = '', value = ''): Row => ({ name, value, clear: false });
  const initialTarget = $derived(server?.publicTarget);
  let name = $state('');
  let transport = $state<'http' | 'stdio'>('http');
  let url = $state('');
  let command = $state('');
  let args = $state('');
  let cwd = $state('');
  let enabled = $state(true);
  let auth = $state<Auth>('none');
  let headers = $state<Row[]>([]);
  let publicEnv = $state<Row[]>([]);
  let env = $state<Row[]>([]);
  let bearer = $state<Row>(row('Authorization'));
  let removing = $state(false);
  let localError = $state('');

  $effect(() => {
    name = server?.name ?? '';
    transport = server?.transport === 'stdio' ? 'stdio' : 'http';
    url = initialTarget?.transport === 'http' ? initialTarget.url : server?.transport === 'http' ? server.target : '';
    command = initialTarget?.transport === 'stdio' ? initialTarget.command : '';
    args = initialTarget?.transport === 'stdio' ? initialTarget.args.join('\n') : '';
    cwd = initialTarget?.transport === 'stdio' ? initialTarget.cwd ?? '' : '';
    enabled = server?.enabled ?? true;
    const names = server?.headerNames ?? [];
    const initialAuth = names.length === 1 && names[0].toLowerCase() === 'authorization' ? 'bearer' : names.length ? 'headers' : 'none';
    auth = initialAuth;
    bearer = row(initialAuth === 'bearer' ? names[0] : 'Authorization');
    headers = names.map((name) => row(name));
    env = (server?.envNames ?? []).map((name) => row(name));
    publicEnv = initialTarget?.transport === 'stdio'
      ? Object.entries(initialTarget.publicEnv).map(([key, value]) => row(key, value)) : [];
  });

  function clearDrafts() {
    bearer.value = '';
    for (const field of [...headers, ...env]) field.value = '';
  }

  onDestroy(clearDrafts);

  function changes(rows: Row[], prefix = ''): McpSecretChanges {
    return Object.fromEntries(rows.flatMap<[string, string | null]>((field) => {
      if (field.clear) return [[field.name.trim(), null]];
      return field.value ? [[field.name.trim(), `${prefix}${field.value}`]] : [];
    }));
  }

  function unique(rows: Row[], caseInsensitive = false): boolean {
    return new Set(rows.map((field) => caseInsensitive ? field.name.trim().toLowerCase() : field.name.trim())).size === rows.length;
  }

  async function submit(event: SubmitEvent) {
    event.preventDefault();
    localError = '';
    let input: McpServerUpsert;
    const common = { name: name.trim(), enabled };
    if (transport === 'http') {
      const rows = auth === 'bearer' ? [bearer] : auth === 'headers' ? headers : [];
      if (!unique(rows, true)) {
        localError = 'Use a different name for each header.';
        return;
      }
      input = {
        ...common, transport, url: url.trim(), managedSecrets: rows.length > 0,
        headerNames: rows.map((field) => field.name.trim()), headerSecrets: changes(rows, auth === 'bearer' ? 'Bearer ' : ''),
      };
    } else {
      if (!unique([...publicEnv, ...env])) {
        localError = 'Use a different name for each environment variable.';
        return;
      }
      const target = initialTarget?.transport === 'stdio' ? initialTarget : null;
      const argsDraft = args === target?.args.join('\n') ? target.args : args ? args.split(/\r?\n/) : [];
      input = {
        ...common, transport, command: command.trim(), args: argsDraft, cwd: cwd.trim() || undefined,
        publicEnv: Object.fromEntries(publicEnv.map((field) => [field.name.trim(), field.value])),
        managedSecrets: env.length > 0, envNames: env.map((field) => field.name.trim()), envSecrets: changes(env),
      };
    }
    if (await store.upsert(input)) {
      clearDrafts();
      onBack();
    }
  }

  async function remove() {
    if (!server) return;
    if (!removing) {
      removing = true;
      return;
    }
    if (await store.remove(server.name)) onBack();
  }
</script>

{#snippet secretInput(field: Row, id: string, label: string, present: boolean)}
  <div class="console-field secret">
    <label for={id}>{label}</label>
    <div class="secret-entry">
      <input {id} type="password" autocomplete="new-password" bind:value={field.value}
        placeholder={present ? '•••• set — leave blank to keep' : ''} disabled={field.clear} />
      {#if present || field.clear}
        <button type="button" class="console-button" aria-pressed={field.clear}
          onclick={() => { field.value = ''; field.clear = !field.clear; }}>{field.clear ? 'Undo clear' : 'Clear'}</button>
      {/if}
    </div>
  </div>
{/snippet}

<form class="console-fields" onsubmit={submit}>
  <h2>{server ? `Edit ${server.name}` : 'Add MCP server'}</h2>
  {#if sessionMemory}<small>Session memory mode: secrets stay in memory until restart.</small>{/if}
  {#if server?.hasLiteralCredentials}
    <small>This server uses credentials from mcp.json. Saving managed credentials replaces those entries.</small>
  {/if}
  <fieldset class="console-fields" disabled={store.busy}>
    <div class="console-field">
      <label for={`${uid}-name`}>Server name</label>
      <input id={`${uid}-name`} bind:value={name} readonly={Boolean(server)} required maxlength="128"
        pattern="[A-Za-z0-9_\-][A-Za-z0-9_.\-]*" spellcheck="false" />
    </div>
    <div class="transport" role="group" aria-label="Transport">
      <button type="button" class="console-button" aria-pressed={transport === 'http'}
        onclick={() => { transport = 'http'; }}>HTTP</button>
      <button type="button" class="console-button" aria-pressed={transport === 'stdio'} disabled={!store.allowStdio}
        onclick={() => { transport = 'stdio'; }}>Stdio</button>
    </div>
    {#if !store.allowStdio}<small>Stdio requires a loopback Ara server.</small>{/if}
    {#if transport === 'http'}
      <div class="console-field">
        <label for={`${uid}-url`}>MCP URL</label>
        <input id={`${uid}-url`} type="url" bind:value={url} required spellcheck="false" />
      </div>
      <div class="console-field">
        <label for={`${uid}-auth`}>Authentication</label>
        <select id={`${uid}-auth`} value={auth} onchange={(event) => {
          auth = event.currentTarget.value as Auth;
        }}>
          <option value="none">None</option>
          <option value="bearer">API Key (Bearer)</option>
          <option value="headers">Custom Header</option>
        </select>
      </div>
      {#if auth === 'bearer'}
        {@render secretInput(bearer, `${uid}-bearer`, 'API key', Boolean(server?.hasCredentials &&
          server.headerNames.some((name) => name.toLowerCase() === 'authorization')))}
      {:else if auth === 'headers'}
        {#each headers as field, index (index)}
          {@const id = `${uid}-header-${index}`}
          <div class="row">
            <div class="console-field">
              <label for={id}>Header name</label>
              <input {id} bind:value={field.name} required spellcheck="false" />
            </div>
            {@render secretInput(field, `${id}-value`, 'Header value', Boolean(server?.hasCredentials &&
              server.headerNames.some((name) => name.toLowerCase() === field.name.trim().toLowerCase())))}
            <button type="button" class="console-button" onclick={() => { field.value = ''; headers.splice(index, 1); }}>Remove header</button>
          </div>
        {/each}
        <button type="button" class="console-button add" disabled={headers.length >= 5}
          onclick={() => headers.push(row())}>Add header</button>
      {/if}
    {:else}
      {#if server && !initialTarget}<small>Enter the full command and arguments from the current configuration.</small>{/if}
      <div class="console-field">
        <label for={`${uid}-command`}>Command</label>
        <input id={`${uid}-command`} bind:value={command} required spellcheck="false" />
      </div>
      <div class="console-field">
        <label for={`${uid}-args`}>Arguments (one per line)</label>
        <textarea id={`${uid}-args`} bind:value={args} rows="2"></textarea>
      </div>
      <div class="console-field">
        <label for={`${uid}-cwd`}>Working directory</label>
        <input id={`${uid}-cwd`} bind:value={cwd} spellcheck="false" />
      </div>
      {#each publicEnv as field, index (index)}
        {@const id = `${uid}-public-${index}`}
        <div class="row">
          <div class="console-field">
            <label for={id}>Public variable</label>
            <input {id} bind:value={field.name} required pattern="[A-Za-z_][A-Za-z0-9_]*" spellcheck="false" />
          </div>
          <div class="console-field">
            <label for={`${id}-value`}>Public value</label>
            <input id={`${id}-value`} bind:value={field.value} />
          </div>
          <button type="button" class="console-button" onclick={() => publicEnv.splice(index, 1)}>Remove variable</button>
        </div>
      {/each}
      <button type="button" class="console-button add" onclick={() => publicEnv.push(row())}>Add public variable</button>
      {#each env as field, index (index)}
        {@const id = `${uid}-env-${index}`}
        <div class="row">
          <div class="console-field">
            <label for={id}>Secret variable</label>
            <input {id} bind:value={field.name} required pattern="[A-Za-z_][A-Za-z0-9_]*" spellcheck="false" />
          </div>
          {@render secretInput(field, `${id}-value`, 'Secret value', Boolean(server?.hasCredentials && server.envNames.includes(field.name.trim())))}
          <button type="button" class="console-button" onclick={() => { field.value = ''; env.splice(index, 1); }}>Remove variable</button>
        </div>
      {/each}
      <button type="button" class="console-button add" onclick={() => env.push(row())}>Add secret variable</button>
    {/if}
    <div>
      <input id={`${uid}-enabled`} type="checkbox" bind:checked={enabled} />
      <label for={`${uid}-enabled`}>Enabled</label>
    </div>
  </fieldset>
  {#if localError}<p class="console-error" role="alert">{localError}</p>{/if}
  <footer>
    {#if server}
      <button type="button" class="console-button remove" disabled={store.busy} onclick={() => void remove()}>
        {removing ? 'Confirm remove' : 'Remove'}
      </button>
    {/if}
    <button type="button" class="console-button" onclick={() => { clearDrafts(); onBack(); }}>Cancel</button>
    <button type="submit" class="console-button primary" disabled={store.busy}>{server ? 'Save changes' : 'Add server'}</button>
  </footer>
</form>

<style>
  h2 { margin: 0; font-size: var(--text-md); overflow-wrap: anywhere; }
  fieldset { border: 0; margin: 0; padding: 0; min-inline-size: 0; }
  .transport, .secret-entry, footer { display: flex; flex-wrap: wrap; gap: var(--sp-2); }
  .transport button[aria-pressed='true'] { border-color: var(--accent); }
  .secret-entry input { flex: 1 1 9rem; min-inline-size: 0; }
  .row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 2fr) auto; align-items: end; gap: var(--sp-2); }
  .add { justify-self: start; }
  small { color: var(--text-muted); }
  footer { justify-content: end; }
  .remove { margin-inline-end: auto; color: var(--err); }
  @container console-dialog (inline-size < 32rem) {
    .row { grid-template-columns: 1fr; padding: var(--sp-2); border: 1px solid var(--border); border-radius: var(--r-md); }
    .row > button { justify-self: start; }
  }
</style>
