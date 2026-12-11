<script lang="ts">
  import type { A2UIActionMessage } from '../lib/a2ui';
  import {
    dispatchBotBoardAction,
    fetchBotBoardSurfaces,
    fetchBotsList,
    type BotProfile,
    type NormalizedBoardTile,
    type ResolvedIdentity,
  } from '../lib/api/bots';
  import { CanvasConfirmationState } from '../lib/stores/canvasConfirmation.svelte';
  import type { ToolConfirmationPayload } from '../lib/types';
  import CanvasToolConfirmDialog from './CanvasToolConfirmDialog.svelte';
  import A2UISurface from './A2UISurface.svelte';
  import Icon from './Icon.svelte';

  interface Props {
    botId: string;
    boardId: string | null;
    authToken: string | null;
    onClose: () => void;
    onOpenBotsManager: () => void;
    onSwitchBot: (nextBotId: string, nextBoardId: string) => void;
  }

  let { botId, boardId, authToken, onClose, onOpenBotsManager, onSwitchBot }: Props = $props();

  let identity = $state<ResolvedIdentity | null>(null);
  let bots = $state<BotProfile[]>([]);
  let tiles = $state<NormalizedBoardTile[]>([]);
  let loading = $state(true);
  let refreshing = $state(false);
  let error = $state<string | null>(null);
  let statusMessage = $state<string | null>(null);

  let scope = $state<'modules' | 'threads'>('modules');
  let generation = 0;
  let submitting = $state(false);
  const approvals = new CanvasConfirmationState(() => {
    error = 'Confirmation expired. Select the action again.';
  });

  const activeBot = $derived(bots.find((b) => b.id === botId || b.handle === botId) ?? null);
  const resolvedBoardId = $derived(boardId || activeBot?.defaultBoardId || 'overview');
  const reqOpts = $derived({ token: authToken });

  async function loadBoard(silent = false): Promise<void> {
    const current = ++generation;
    approvals.clear();
    if (silent) {
      refreshing = true;
    } else {
      tiles = [];
      statusMessage = null;
      submitting = false;
      loading = true;
    }
    error = null;
    try {
      const list = await fetchBotsList(reqOpts);
      if (current !== generation) return;
      identity = list.identity;
      bots = list.bots;
      const target = list.bots.find((b) => b.id === botId || b.handle === botId);
      if (!target) {
        tiles = [];
        error = `Bot "${botId}" was not found or is not accessible to your account.`;
        return;
      }
      const board = await fetchBotBoardSurfaces(reqOpts, target.baseUrl, boardId || target.defaultBoardId || 'overview');
      if (current !== generation) return;
      scope = board.scope;
      tiles = board.tiles;
    } catch (err) {
      if (current !== generation) return;
      error = err instanceof Error ? err.message : 'Unable to load Live Board.';
    } finally {
      if (current === generation) {
        loading = false;
        refreshing = false;
      }
    }
  }

  $effect(() => {
    void botId;
    void boardId;
    void loadBoard();
    return () => {
      generation++;
      approvals.clear();
    };
  });

  function handleDataChange(instanceId: string, nextDataModel: Record<string, unknown>): void {
    tiles = tiles.map((tile) =>
      tile.id === instanceId
        ? { ...tile, surface: { ...tile.surface, dataModel: nextDataModel } }
        : tile,
    );
  }

  async function handleAction(
    tile: NormalizedBoardTile, action: A2UIActionMessage['action'], approval?: ToolConfirmationPayload,
  ): Promise<void> {
    if (!activeBot || submitting || refreshing || approvals.pending) return;
    const current = generation;
    const requestGen = approvals.begin();
    const projectId = activeBot.id;
    const threadId = resolvedBoardId;
    submitting = true;
    statusMessage = null;
    error = null;
    try {
      const confirmation = await dispatchBotBoardAction(reqOpts, activeBot.baseUrl, threadId, scope, {
        surfaceId: tile.surface.surfaceId,
        instanceId: tile.id,
        actionId: action.name,
        sourceComponentId: action.sourceComponentId,
        payload: action.context ?? {},
        dataModel: tile.surface.dataModel,
      }, approval);
      if (current !== generation) return;
      if (confirmation) {
        approvals.offer(requestGen, {
          projectId, threadId, confirmation, instanceId: tile.id, surfaceId: tile.surface.surfaceId,
          actionId: action.name, sourceComponentId: action.sourceComponentId, action,
        });
        return;
      }
      statusMessage = 'Updated board.';
      submitting = false;
      await loadBoard(true);
    } catch (err) {
      if (current === generation) error = err instanceof Error ? err.message : 'Action failed.';
    } finally {
      if (current === generation) submitting = false;
    }
  }

  function confirmAction() {
    const pending = approvals.take();
    if (!pending || pending.projectId !== activeBot?.id || pending.threadId !== resolvedBoardId) return;
    const tile = tiles.find((t) => t.id === pending.instanceId && t.surface.surfaceId === pending.surfaceId);
    if (tile) void handleAction(tile, pending.action, pending.confirmation);
  }
</script>

<section class="bot-board-shell" aria-label="Bot Live Board">
  <header class="bot-board-header">
    <div class="bot-board-title-group">
      {#if !identity || identity.uiPreset === 'workbench'}
        <button
          type="button"
          class="board-btn"
          onclick={onClose}
          aria-label="Back to workbench"
        >
          <Icon name="arrow-left" size={16} />
          <span>Workbench</span>
        </button>
      {/if}
      <div class="board-heading">
        <h1>{activeBot ? activeBot.displayName : `@${botId}`}</h1>
        <p class="board-subtitle">
          Board: <code>{resolvedBoardId}</code>
          {#if identity}
            · {identity.displayName}
          {/if}
        </p>
      </div>
    </div>

    <div class="bot-board-actions">
      <button
        type="button"
        class="board-btn"
        onclick={() => void loadBoard(true)}
        disabled={refreshing || submitting || loading}
        aria-label="Refresh Live Board"
      >
        <Icon name="refresh-cw" size={15} />
        <span>{refreshing ? 'Syncing…' : 'Refresh'}</span>
      </button>
      <button type="button" class="board-btn" onclick={onOpenBotsManager}>
        <Icon name="sparkles" size={15} />
        <span>Bots</span>
      </button>
    </div>
  </header>

  {#if bots.length > 1}
    <nav class="bot-switcher" aria-label="Switch bot board">
      {#each bots as bot (bot.id)}
        <button
          type="button"
          class="bot-pill"
          aria-current={activeBot?.id === bot.id ? 'page' : undefined}
          onclick={() => onSwitchBot(bot.id, bot.defaultBoardId)}
        >
          <span>@{bot.handle}</span>
        </button>
      {/each}
    </nav>
  {/if}

  <main class="bot-board-content">
    {#if error}
      <div class="board-banner board-error" role="alert">
        <Icon name="circle-alert" size={16} />
        <span>{error}</span>
      </div>
    {/if}
    {#if statusMessage}
      <div class="board-banner board-status" role="status">
        <Icon name="circle-check" size={16} />
        <span>{statusMessage}</span>
      </div>
    {/if}

    {#if loading}
      <p class="board-empty" role="status">Loading Live Board…</p>
    {:else if tiles.length === 0}
      <div class="board-empty-card">
        <h2>No live widgets on this board yet</h2>
        <p>
          Message <strong>@{activeBot?.handle ?? botId}</strong> in Slack (or Ara) and ask it to build or update
          its interactive board — it will appear right here automatically.
        </p>
      </div>
    {:else}
      <div class="board-grid">
        {#each tiles as tile (tile.id)}
          <div class="board-tile">
            <A2UISurface
              surface={tile.surface}
              instanceId={tile.id}
              title={tile.title}
              onAction={(msg) => void handleAction(tile, msg.action)}
              onDataChange={(_, data) => handleDataChange(tile.id, data)}
            />
          </div>
        {/each}
      </div>
    {/if}
  </main>
</section>

<CanvasToolConfirmDialog
  pending={approvals.pending}
  onConfirm={confirmAction}
  onCancel={() => approvals.clear()}
/>

<style>
  .bot-board-shell {
    position: fixed;
    inset: 0;
    z-index: 45;
    display: flex;
    flex-direction: column;
    background: var(--bg);
    color: var(--text);
    padding-top: env(safe-area-inset-top, 0px);
    padding-bottom: env(safe-area-inset-bottom, 0px);
  }

  .bot-board-header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: var(--sp-2);
    padding: var(--sp-3) max(var(--sp-3), env(safe-area-inset-right, 0px)) var(--sp-3)
      max(var(--sp-3), env(safe-area-inset-left, 0px));
    border-bottom: 1px solid var(--border);
    background: var(--surface-raised);
  }

  .bot-board-title-group,
  .bot-board-actions {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-inline-size: 0;
  }

  .board-heading {
    min-inline-size: 0;
  }

  .board-heading h1 {
    margin: 0;
    font-size: var(--text-base);
    font-weight: 600;
    text-wrap: balance;
  }

  .board-subtitle {
    margin: 0;
    font-size: var(--text-xs);
    color: var(--text-muted);
    text-wrap: pretty;
  }

  .board-btn,
  .bot-pill {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1h);
    min-block-size: max(2.25rem, var(--target-size));
    padding: 0 var(--sp-3);
    border-radius: var(--r-full);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    font-weight: 500;
    cursor: pointer;
    flex: none;
  }

  .bot-switcher {
    display: flex;
    gap: var(--sp-1h);
    overflow-x: auto;
    padding: var(--sp-2) var(--sp-3);
    border-bottom: 1px solid var(--border-faint);
    background: var(--surface);
  }

  .bot-pill[aria-current='page'] {
    border-color: var(--accent);
    color: var(--accent-text);
    background: color-mix(in oklab, var(--accent) 12%, var(--surface));
  }

  .bot-board-content {
    flex: 1;
    overflow-y: auto;
    padding: var(--sp-3);
    container: bot-board / inline-size;
  }

  .board-grid {
    display: grid;
    grid-template-columns: 1fr;
    gap: var(--sp-3);
    max-inline-size: 72rem;
    margin-inline: auto;
  }

  @container bot-board (inline-size >= 52rem) {
    .board-grid {
      grid-template-columns: repeat(2, minmax(0, 1fr));
    }
  }

  .board-tile {
    min-inline-size: 0;
  }

  .board-banner {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    padding: var(--sp-2h) var(--sp-3);
    margin-bottom: var(--sp-3);
    border-radius: var(--r-md);
    font-size: var(--text-sm);
    max-inline-size: 72rem;
    margin-inline: auto;
  }

  .board-error {
    background: color-mix(in oklab, var(--danger, #e11d48) 14%, var(--surface));
    border: 1px solid color-mix(in oklab, var(--danger, #e11d48) 45%, var(--border));
  }

  .board-status {
    background: color-mix(in oklab, var(--accent) 12%, var(--surface));
    border: 1px solid var(--border);
  }

  .board-empty,
  .board-empty-card {
    max-inline-size: 36rem;
    margin: var(--sp-6) auto;
    padding: var(--sp-4);
    border-radius: var(--r-lg);
    border: 1px solid var(--border);
    background: var(--surface-raised);
    text-wrap: pretty;
  }

  .board-empty-card h2 {
    margin: 0 0 var(--sp-2);
    font-size: var(--text-base);
    text-wrap: balance;
  }

  .board-empty-card p {
    margin: 0;
    color: var(--text-muted);
    font-size: var(--text-sm);
  }
</style>
