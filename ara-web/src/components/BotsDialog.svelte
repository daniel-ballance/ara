<script lang="ts">
  import { attachBackdropLightDismiss } from '../lib/sheet';
  import {
    addBotRoutine,
    configureBotSlack,
    createBotProfile,
    fetchBotDetail,
    fetchBotsList,
    fetchBotTemplates,
    fetchPeerActivity,
    fetchSlackManifest,
    fetchSlackStatus,
    reconnectBotSlack,
    saveBotSoul,
    toggleBotRoutine,
    type BotProfile,
    type BotRoutine,
    type BotTemplate,
    type PeerWakeAudit,
    type ResolvedIdentity,
    type SlackBridgeStatus,
  } from '../lib/api/bots';
  import Icon from './Icon.svelte';

  interface Props {
    open: boolean;
    authToken: string | null;
    onClose: () => void;
    onOpenBoard: (botId: string, boardId: string) => void;
  }

  let { open, authToken, onClose, onOpenBoard }: Props = $props();

  let dialogEl: HTMLDialogElement | undefined = $state();
  let activeTab = $state<'bots' | 'slack' | 'peers'>('bots');
  let identity = $state<ResolvedIdentity | null>(null);
  let bots = $state<BotProfile[]>([]);
  let templates = $state<BotTemplate[]>([]);
  let slackBridges = $state<SlackBridgeStatus[]>([]);
  let peerActivity = $state<PeerWakeAudit[]>([]);
  let selectedBotId = $state<string | null>(null);
  let soulDraft = $state('');
  let routines = $state<BotRoutine[]>([]);
  let notice = $state<string | null>(null);
  let error = $state<string | null>(null);

  // Quick-create form fields
  let newHandle = $state('');
  let newName = $state('');
  let newTemplate = $state('meals');
  let newOwner = $state('');

  // Quick routine form fields
  let routineName = $state('');
  let routineCron = $state('0 7 * * 1-5');
  let routinePrompt = $state('');

  // Quick Slack token form fields (write-only)
  let slackBotToken = $state('');
  let slackAppToken = $state('');
  let slackChannels = $state('');
  let slackAllowedUsers = $state('');
  let slackFlatDm = $state(true);

  const reqOpts = $derived({ token: authToken });
  const selectedBot = $derived(bots.find((b) => b.id === selectedBotId) ?? bots[0] ?? null);

  $effect(() => {
    const el = dialogEl;
    if (!el) return;
    return attachBackdropLightDismiss(el);
  });

  $effect(() => {
    const el = dialogEl;
    if (!el) return;
    if (open && !el.open) {
      el.showModal();
      void loadAll();
    } else if (!open && el.open) {
      el.close();
    }
  });

  async function loadAll(): Promise<void> {
    error = null;
    try {
      const [botRes, tplRes, slackRes, peerRes] = await Promise.all([
        fetchBotsList(reqOpts),
        fetchBotTemplates(reqOpts),
        fetchSlackStatus(reqOpts),
        fetchPeerActivity(reqOpts),
      ]);
      identity = botRes.identity;
      bots = botRes.bots;
      templates = tplRes;
      slackBridges = slackRes;
      peerActivity = peerRes;
      const target = bots.find((b) => b.id === selectedBotId) ?? bots[0] ?? null;
      selectedBotId = target?.id ?? null;
      if (target) await loadDetail(target.id);
    } catch (err) {
      error = err instanceof Error ? err.message : 'Unable to load bots.';
    }
  }

  async function loadDetail(botId: string): Promise<void> {
    try {
      const detail = await fetchBotDetail(reqOpts, botId);
      soulDraft = detail.soul;
      routines = detail.routines;
      slackChannels = detail.bot.slack.channelIds.join(', ');
      slackAllowedUsers = detail.bot.slack.allowedSlackUserIds.join(', ');
      slackFlatDm = detail.bot.slack.flatDmTimeline;
    } catch (err) {
      error = err instanceof Error ? err.message : 'Unable to load bot details.';
    }
  }

  async function handleCreateBot(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    if (!newHandle.trim()) return;
    error = null;
    notice = null;
    try {
      const created = await createBotProfile(reqOpts, {
        handle: newHandle.trim(),
        displayName: newName.trim() || undefined,
        template: newTemplate,
        ownerUserId: newOwner.trim() || undefined,
      });
      newHandle = '';
      newName = '';
      selectedBotId = created.id;
      notice = `Created @${created.handle}.`;
      await loadAll();
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to create bot.';
    }
  }

  async function handleSaveSoul(): Promise<void> {
    if (!selectedBot) return;
    error = null;
    try {
      await saveBotSoul(reqOpts, selectedBot.id, soulDraft);
      notice = `Saved SOUL.md for @${selectedBot.handle}.`;
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to save SOUL.md.';
    }
  }

  async function handleAddRoutine(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    if (!selectedBot || !routineName.trim() || !routinePrompt.trim()) return;
    error = null;
    try {
      await addBotRoutine(reqOpts, selectedBot.id, {
        name: routineName.trim(),
        prompt: routinePrompt.trim(),
        cron: routineCron.trim() || undefined,
      });
      routineName = '';
      routinePrompt = '';
      notice = 'Routine added.';
      await loadDetail(selectedBot.id);
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to add routine.';
    }
  }

  async function handleCopyManifest(): Promise<void> {
    if (!selectedBot) return;
    try {
      const manifest = await fetchSlackManifest(reqOpts, selectedBot.id);
      await navigator.clipboard?.writeText(JSON.stringify(manifest, null, 2));
      notice = `Copied Slack App Manifest JSON for @${selectedBot.handle}.`;
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to copy manifest.';
    }
  }

  async function handleSaveSlack(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    if (!selectedBot) return;
    error = null;
    try {
      await configureBotSlack(reqOpts, selectedBot.id, {
        enabled: true,
        botToken: slackBotToken.trim() || undefined,
        appToken: slackAppToken.trim() || undefined,
        channelIds: slackChannels.split(',').map((s) => s.trim()).filter(Boolean),
        allowedSlackUserIds: slackAllowedUsers.split(',').map((s) => s.trim()).filter(Boolean),
        flatDmTimeline: slackFlatDm,
      });
      slackBotToken = '';
      slackAppToken = '';
      await reconnectBotSlack(reqOpts, selectedBot.id);
      notice = `Saved and reconnected Slack bridge for @${selectedBot.handle}.`;
      await loadAll();
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to configure Slack.';
    }
  }
</script>

<dialog
  bind:this={dialogEl}
  class="bots-dialog"
  {...{ closedby: 'any' } as Record<string, string>}
  aria-labelledby="bots-dialog-title"
  onclose={() => {
    if (dialogEl) dialogEl.returnValue = '';
    if (open) onClose();
  }}
>
  <div class="bots-dialog-inner">
    <header class="bots-dialog-header">
      <div>
        <h1 id="bots-dialog-title">Bots, Peers &amp; Slack</h1>
        {#if identity}
          <p class="bots-identity">
            Signed in as <strong>{identity.displayName}</strong> ({identity.source} · {identity.role})
          </p>
        {/if}
      </div>
      <button type="button" class="icon-close-btn" aria-label="Close bots dialog" onclick={onClose}>
        <Icon name="x" size={16} />
      </button>
    </header>

    <div class="bots-tablist" role="tablist" aria-label="Bot management sections">
      <button
        type="button"
        role="tab"
        id="tab-bots"
        aria-selected={activeTab === 'bots'}
        onclick={() => (activeTab = 'bots')}
      >
        Bots ({bots.length})
      </button>
      <button
        type="button"
        role="tab"
        id="tab-slack"
        aria-selected={activeTab === 'slack'}
        onclick={() => (activeTab = 'slack')}
      >
        Slack Bridges
      </button>
      <button
        type="button"
        role="tab"
        id="tab-peers"
        aria-selected={activeTab === 'peers'}
        onclick={() => (activeTab = 'peers')}
      >
        Peer Activity ({peerActivity.length})
      </button>
    </div>

    {#if error}
      <p class="bots-banner bots-error" role="alert">{error}</p>
    {/if}
    {#if notice}
      <p class="bots-banner bots-notice" role="status">{notice}</p>
    {/if}

    <div class="bots-panel-body" role="tabpanel" aria-labelledby="tab-bots" hidden={activeTab !== 'bots'}>
      <div class="bots-grid">
        <div class="bots-list">
          {#each bots as bot (bot.id)}
            <div class="bot-card" data-selected={selectedBot?.id === bot.id || undefined}>
              <button
                type="button"
                class="bot-select-btn"
                onclick={() => {
                  selectedBotId = bot.id;
                  void loadDetail(bot.id);
                }}
              >
                <strong>{bot.displayName}</strong>
                <span>@{bot.handle} · {bot.kind}</span>
              </button>
              <button
                type="button"
                class="board-launch-btn"
                onclick={() => {
                  onClose();
                  onOpenBoard(bot.id, bot.defaultBoardId);
                }}
              >
                Live Board
              </button>
            </div>
          {/each}

          {#if identity?.role === 'admin'}
            <form class="bot-form" onsubmit={handleCreateBot}>
              <h2>New Bot</h2>
              <input bind:value={newHandle} placeholder="handle (e.g. meals)" required />
              <input bind:value={newName} placeholder="Display name (optional)" />
              <select bind:value={newTemplate} aria-label="Template">
                {#each templates as tpl (tpl.id)}
                  <option value={tpl.id}>{tpl.displayName} ({tpl.kind})</option>
                {/each}
              </select>
              {#if newTemplate === 'personal'}
                <input bind:value={newOwner} placeholder="Owner user id" />
              {/if}
              <button type="submit" class="primary-btn">Create Bot</button>
            </form>
          {/if}
        </div>

        {#if selectedBot}
          <div class="bot-detail">
            <h2>@{selectedBot.handle} Persona (SOUL.md)</h2>
            <textarea bind:value={soulDraft} rows="6" aria-label="SOUL.md instructions"></textarea>
            <button type="button" class="primary-btn" onclick={handleSaveSoul}>Save SOUL.md</button>

            <h2>Routines ({routines.length})</h2>
            <ul class="routine-list">
              {#each routines as rt (rt.id)}
                <li>
                  <span><strong>{rt.name}</strong> · <code>{rt.cron ?? `${rt.intervalSeconds}s`}</code></span>
                  <button
                    type="button"
                    class="board-launch-btn"
                    onclick={async () => {
                      await toggleBotRoutine(reqOpts, selectedBot.id, rt.id, !rt.enabled);
                      await loadDetail(selectedBot.id);
                    }}
                  >
                    {rt.enabled ? 'Pause' : 'Enable'}
                  </button>
                </li>
              {/each}
            </ul>

            <form class="bot-form" onsubmit={handleAddRoutine}>
              <input bind:value={routineName} placeholder="Routine name" required />
              <input bind:value={routineCron} placeholder="Cron (e.g. 0 7 * * 1-5)" />
              <input bind:value={routinePrompt} placeholder="Prompt to run" required />
              <button type="submit" class="board-launch-btn">Add Routine</button>
            </form>
          </div>
        {/if}
      </div>
    </div>

    <div class="bots-panel-body" role="tabpanel" aria-labelledby="tab-slack" hidden={activeTab !== 'slack'}>
      <ul class="status-list">
        {#each slackBridges as row (row.botId)}
          <li>
            <span><strong>@{row.handle}</strong> ({row.displayName})</span>
            <code>{row.socket.state}</code>
          </li>
        {/each}
      </ul>
      {#if selectedBot && identity?.role === 'admin'}
        <div class="slack-actions">
          <button type="button" class="board-launch-btn" onclick={handleCopyManifest}>
            <Icon name="copy" size={14} />
            <span>Copy Manifest JSON (@{selectedBot.handle})</span>
          </button>
        </div>
        <form class="bot-form" onsubmit={handleSaveSlack}>
          <h2>Configure @{selectedBot.handle} Slack Socket Mode</h2>
          <input type="password" bind:value={slackBotToken} placeholder="Bot Token (xoxb-..., leave blank to keep)" />
          <input type="password" bind:value={slackAppToken} placeholder="App Token (xapp-..., leave blank to keep)" />
          <input bind:value={slackChannels} placeholder="Channel IDs (comma-separated)" />
          <input bind:value={slackAllowedUsers} placeholder="Allowed Slack User IDs (comma-separated)" />
          <label class="checkbox-row">
            <input type="checkbox" bind:checked={slackFlatDm} />
            <span>Continuous flat DM timeline (don't force threads in 1:1 DMs)</span>
          </label>
          <button type="submit" class="primary-btn">Save &amp; Connect Slack</button>
        </form>
      {/if}
    </div>

    <div class="bots-panel-body" role="tabpanel" aria-labelledby="tab-peers" hidden={activeTab !== 'peers'}>
      {#if peerActivity.length === 0}
        <p class="bots-identity">No peer messages recorded yet.</p>
      {:else}
        <ul class="status-list">
          {#each peerActivity as ev (ev.id)}
            <li>
              <span>
                <strong>@{ev.senderHandle}</strong> → <strong>@{ev.recipientHandle}</strong>
                (hop {ev.hopCount}, {ev.wakeDecision})
              </span>
              <span class="peer-preview">{ev.preview}</span>
            </li>
          {/each}
        </ul>
      {/if}
    </div>
  </div>
</dialog>

<style>
  .bots-dialog {
    margin: auto;
    padding: 0;
    border: 1px solid var(--border);
    border-radius: var(--r-xl);
    background: var(--surface-raised);
    color: var(--text);
    inline-size: min(56rem, calc(100vw - 1.5rem));
    max-block-size: min(86dvh, 46rem);
  }

  .bots-dialog:modal {
    overscroll-behavior: contain;
  }

  .bots-dialog::backdrop {
    background: rgb(0 0 0 / 0.55);
    overflow: hidden;
    overscroll-behavior: contain;
  }

  .bots-dialog-inner {
    display: flex;
    flex-direction: column;
    max-block-size: min(86dvh, 46rem);
    overflow: hidden;
  }

  .bots-dialog-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-3) var(--sp-4);
    border-bottom: 1px solid var(--border);
  }

  .bots-dialog-header h1 {
    margin: 0;
    font-size: var(--text-base);
    text-wrap: balance;
  }

  .bots-identity {
    margin: 2px 0 0;
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .icon-close-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-inline-size: var(--target-size);
    min-block-size: var(--target-size);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
    cursor: pointer;
  }

  .bots-tablist {
    display: flex;
    overflow-x: auto;
    gap: var(--sp-1);
    padding: 0 var(--sp-4);
    border-bottom: 1px solid var(--border);
  }

  .bots-tablist [role='tab'] {
    position: relative;
    flex: none;
    min-block-size: max(2.5rem, var(--target-size));
    padding: 0 var(--sp-3);
    border: none;
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-sm);
    cursor: pointer;
  }

  .bots-tablist [role='tab'][aria-selected='true'] {
    color: var(--text);
  }

  .bots-tablist [role='tab'][aria-selected='true']::after {
    content: '';
    position: absolute;
    inset: auto 0 0;
    border-block-end: 2px solid var(--accent);
  }

  .bots-panel-body {
    overflow-y: auto;
    padding: var(--sp-4);
  }

  .bots-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(16rem, 1fr));
    gap: var(--sp-4);
  }

  .bots-list,
  .bot-detail,
  .bot-form {
    display: flex;
    flex-direction: column;
    gap: var(--sp-2);
    min-inline-size: 0;
  }

  .bot-card {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface);
  }

  .bot-card[data-selected='true'] {
    border-color: var(--accent);
  }

  .bot-select-btn {
    all: unset;
    display: flex;
    flex-direction: column;
    flex: 1;
    min-inline-size: 0;
    cursor: pointer;
    font-size: var(--text-xs);
  }

  .board-launch-btn,
  .primary-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--sp-1h);
    min-block-size: max(2rem, var(--target-size));
    padding: 0 var(--sp-3);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    cursor: pointer;
  }

  .primary-btn {
    background: var(--accent);
    color: var(--accent-contrast, #fff);
    border-color: var(--accent);
  }

  .bot-form input,
  .bot-form select,
  .bot-detail textarea {
    min-block-size: var(--target-size);
    padding: var(--sp-1h) var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
    font: inherit;
    font-size: var(--text-xs);
  }

  .checkbox-row {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    min-block-size: var(--target-size);
    font-size: var(--text-xs);
  }

  .routine-list,
  .status-list {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: var(--sp-1h);
  }

  .routine-list li,
  .status-list li {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-2);
    border-radius: var(--r-md);
    border: 1px solid var(--border-faint);
    font-size: var(--text-xs);
  }

  .peer-preview {
    color: var(--text-muted);
    overflow-wrap: break-word;
  }

  .bots-banner {
    margin: var(--sp-2) var(--sp-4) 0;
    padding: var(--sp-2) var(--sp-3);
    border-radius: var(--r-md);
    font-size: var(--text-xs);
  }

  .bots-error {
    background: color-mix(in oklab, var(--danger, #e11d48) 14%, var(--surface));
  }

  .bots-notice {
    background: color-mix(in oklab, var(--accent) 14%, var(--surface));
  }

  .slack-actions {
    margin: var(--sp-2) 0;
  }
</style>
