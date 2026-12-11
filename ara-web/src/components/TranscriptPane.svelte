<script lang="ts">
  import Icon from './Icon.svelte';
  import TranscriptLanding from './TranscriptLanding.svelte';
  import LazyMount from './LazyMount.svelte';
  import { lazyA2UISurface, lazyMessageRow, lazyWorkGroup } from '../lib/lazyComponents';
  import { surfaceRecordToA2UIState } from '../lib/a2ui';
  import { formatDuration } from '../lib/format';
  import type { TimelineRow } from '../lib/timelineRows';
  import type { buildTurnMeta } from '../lib/transcriptTurns';
  import type { WorkbenchStore } from '../lib/stores/workbench.svelte';
  import type { SessionSummary, SurfaceRecord } from '../lib/types';

  interface Props {
    store: WorkbenchStore;
    timelineEl?: HTMLElement;
    transcriptInnerEl?: HTMLElement;
    tabStageActive: boolean;
    hideWhileHydrating: boolean;
    timelineRows: TimelineRow[];
    turnMeta: ReturnType<typeof buildTurnMeta>;
    activeTurnId: string | null;
    activeSummary?: SessionSummary;
    isActiveScratch: boolean;
    elapsedMs: number;
    workOverrides: Record<string, boolean>;
    isFollowingBottom: boolean;
    mobileKeyboardOpen: boolean;
    vvPinned: boolean;
    handleTimelineScroll: () => void;
    handleSubmitPrompt: (text: string) => void;
    handleReusePrompt: (text: string) => void;
    handleWorkOverride: (groupId: string, open: boolean) => void;
    withScrollAnchorPreserved: (fn: () => void) => void;
    jumpToTurn: (anchorId: string) => void;
    jumpToLatest: () => void;
    onSignIn: () => void;
  }

  let {
    store, timelineEl = $bindable(), transcriptInnerEl = $bindable(), tabStageActive,
    hideWhileHydrating, timelineRows, turnMeta, activeTurnId, activeSummary, isActiveScratch,
    elapsedMs, workOverrides, isFollowingBottom, mobileKeyboardOpen, vvPinned,
    handleTimelineScroll, handleSubmitPrompt, handleReusePrompt, handleWorkOverride,
    withScrollAnchorPreserved, jumpToTurn, jumpToLatest, onSignIn,
  }: Props = $props();

</script>
{#snippet managedCard(surface: SurfaceRecord)}
  {#if surface.payload.kind === 'a2ui'}
    <LazyMount component={lazyA2UISurface}>
      {#snippet children(A2UISurface)}
        <A2UISurface
          surface={surfaceRecordToA2UIState(surface)}
          instanceId={surface.instanceId}
          title={surface.payload.title ?? null}
          stale={surface.stale}
          lastInteraction={surface.lastInteraction ?? null}
          getCustomRenderer={(kind) => store.customizations.getRenderer(kind)}
          customVersion={store.customizations.componentVersion}
          onAction={(msg) => void store.triggerSurfaceAction(surface.instanceId, msg)}
          onDataChange={(_sid, nextModel) =>
            store.updateManagedSurfaceDataModel(surface.instanceId, nextModel)}
          onPin={() => withScrollAnchorPreserved(() => void store.promoteSurface(surface.instanceId))}
          onCopied={(msg) => store.announce(msg)}
        />
      {/snippet}
    </LazyMount>
  {/if}
{/snippet}

<div class="timeline-stage" hidden={tabStageActive}>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex (keyboard access to the scroll container) -->
  <main
    bind:this={timelineEl}
    id="main-content"
    tabindex="0"
    class="timeline-viewport messages-timeline-scroll"
    class:hydrating={hideWhileHydrating}
    onscroll={handleTimelineScroll}
  >
    <div bind:this={transcriptInnerEl} class="transcript-inner">
    <TranscriptLanding {store} compact={mobileKeyboardOpen} empty={timelineRows.length === 0} {isActiveScratch} {onSignIn} {handleSubmitPrompt} />

    {#each timelineRows as row (row.id)}
      {@const turnAnchor = turnMeta.turnAnchorByRowId.get(row.id)}
      {@const rowTurnIndex = turnMeta.turnIndexByRowId.get(row.id) ?? -1}
      <!-- svelte-ignore a11y_no_noninteractive_tabindex (programmatic focus target for turn minimap jump) -->
      <div
        class="timeline-row-anchor"
        id={turnAnchor}
        tabindex={turnAnchor ? -1 : undefined}
        data-row-id={row.id}
        data-turn-anchor={turnAnchor ? '' : undefined}
      >
      {#if row.rowKind === 'message'}
        <LazyMount component={lazyMessageRow}>
          {#snippet children(MessageRow)}
            <MessageRow
              role={row.item.kind}
              text={row.item.text}
              attachments={row.item.kind === 'user' ? row.item.attachments : undefined}
              done={row.item.kind === 'assistant' ? row.item.done : true}
              perfRunId={row.item.kind === 'assistant' ? row.item.perfRunId : undefined}
              timestamp={row.item.kind === 'assistant'
                ? (row.item.completedAtMs ??
                  (row.id === turnMeta.lastAssistantRowId
                    ? (activeSummary?.last_run_completed_at ?? activeSummary?.updated_at ?? null)
                    : null))
                : undefined}
              onReusePrompt={row.item.kind === 'user' ? handleReusePrompt : undefined}
              onFork={row.item.kind === 'assistant' && !store.isRunning && store.connected && rowTurnIndex >= 0
                ? () => void store.forkActiveSession(rowTurnIndex)
                : undefined}
              onCopied={(msg) => store.announce(msg)}
            />
          {/snippet}
        </LazyMount>
      {:else if row.rowKind === 'work'}
        <LazyMount component={lazyWorkGroup}>
          {#snippet children(WorkGroup)}
            <WorkGroup
              group={row}
              forcedOpen={workOverrides[row.id] ?? null}
              onToggleOverride={handleWorkOverride}
              onCopied={(msg) => store.announce(msg)}
            />
          {/snippet}
        </LazyMount>
      {:else if row.rowKind === 'inline-surface'}
        {@render managedCard(row.surface)}
      {:else if row.rowKind === 'promoted-pill'}
        {#if row.liveOnCanvas}
          <button
            type="button"
            class="promoted-pill"
            onclick={() => store.jumpToCanvasTile(row.surface.instanceId)}
            aria-label="Jump to {row.surface.payload.title || row.surface.surfaceId} on Canvas"
          >
            <Icon name="layout-dashboard" size={13} />
            <span class="promoted-pill-title">{row.surface.payload.title || row.surface.surfaceId}</span>
            <span class="promoted-pill-sep">·</span>
            <span class="promoted-pill-meta">Live on Canvas</span>
            <Icon name="arrow-up-right" size={13} />
          </button>
        {:else}
          <div class="promoted-pill retired" role="note">
            <Icon name="layout-dashboard" size={13} />
            <span class="promoted-pill-title">{row.surface.payload.title || row.surface.surfaceId}</span>
            <span class="promoted-pill-sep">·</span>
            <span class="promoted-pill-meta">Removed</span>
          </div>
        {/if}
      {:else if row.rowKind === 'earlier-surfaces'}
        <details class="earlier-cards-group">
          <summary class="earlier-cards-summary">
            <Icon name="layers" size={13} />
            <span>Earlier cards ({row.surfaces.length})</span>
          </summary>
          <div class="earlier-cards-body">
            {#each row.surfaces as sf (sf.instanceId)}
              {@render managedCard(sf)}
            {/each}
          </div>
        </details>
      {:else if row.rowKind === 'surface-action'}
        <div class="surface-action-chip" role="status">
          <Icon name="corner-down-left" size={12} />
          <span class="surface-action-title">{row.item.title}</span>
          <span class="promoted-pill-sep">·</span>
          <span class="surface-action-label">{row.item.label}</span>
          {#if row.item.mode === 'steer'}
            <span class="surface-action-mode">steer</span>
          {/if}
        </div>
      {:else if row.rowKind === 'surface'}
        {#if row.item.kind === 'a2ui'}
          {@const a2uiSurface = row.item.surface}
          <LazyMount component={lazyA2UISurface}>
            {#snippet children(A2UISurface)}
              <A2UISurface
                surface={a2uiSurface}
                disabled={store.isRunning}
                getCustomRenderer={(kind) => store.customizations.getRenderer(kind)}
                customVersion={store.customizations.componentVersion}
                onAction={(msg) => void store.triggerA2UIAction(msg)}
                onDataChange={(sid, nextModel) => store.updateA2UIDataModel(sid, nextModel)}
                onCopied={(msg) => store.announce(msg)}
              />
            {/snippet}
          </LazyMount>
        {:else}
          <section
            class="mcp-app-card"
            data-timeline-row-kind="surface"
            aria-label="MCP App {row.item.resourceUri}"
          >
            <div class="mcp-app-header">
              <Icon name="app-window" size={14} />
              <code>{row.item.resourceUri}</code>
            </div>
            <div class="mcp-app-body">
              <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
              <pre
                class="code-scroll"
                role="region"
                aria-label="MCP App output"
                tabindex="0"
              ><code>{JSON.stringify(row.item.result, null, 2)}</code></pre>
            </div>
          </section>
        {/if}
      {:else if row.rowKind === 'notice'}
        <div class="notice-row" data-level={row.item.level} role="status">
          <span class="notice-icon" data-level={row.item.level}>
            <Icon
              name={row.item.level === 'error'
                ? 'circle-x'
                : row.item.level === 'warning'
                  ? 'triangle-alert'
                  : 'info'}
              size={14}
            />
          </span>
          <span class="notice-text">{row.item.text}</span>
        </div>
      {/if}
      </div>
    {/each}

    {#if store.isRunning}
      <div class="working-tail" aria-live="off">
        <span class="working-spinner">
          <Icon name="loader-circle" size={14} class="spin" />
        </span>
        <span class="shimmer">Working…</span>
        {#if formatDuration(elapsedMs)}
          <span class="working-elapsed">{formatDuration(elapsedMs)}</span>
        {/if}
      </div>
    {/if}
  </div>
  </main>

  {#if turnMeta.userTurns.length >= 2 && !hideWhileHydrating}
    <nav class="turn-minimap" aria-label="Conversation turns">
      {#each turnMeta.userTurns as turn (turn.id)}
        <a
          href="#{turn.anchorId}"
          class="turn-tick"
          class:target-current={activeTurnId === turn.anchorId}
          aria-current={activeTurnId === turn.anchorId ? 'true' : undefined}
          aria-label="Turn {turn.index + 1}: {turn.label}"
          title="Turn {turn.index + 1}: {turn.label}"
          onclick={(e) => {
            e.preventDefault();
            jumpToTurn(turn.anchorId);
          }}
        >
          <span class="turn-tick-bar" aria-hidden="true"></span>
        </a>
      {/each}
    </nav>
  {/if}

  {#if !isFollowingBottom && timelineRows.length > 0 && !mobileKeyboardOpen && !vvPinned}
    <button
      type="button"
      class="jump-latest-btn"
      onclick={jumpToLatest}
      aria-label="Jump to latest message"
      title="Jump to latest message"
    >
      <Icon name="arrow-down" size={15} />
      <span class="jump-latest-label">Latest</span>
    </button>
  {/if}
</div>

<style>

  .mcp-app-card {
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface);
    overflow: clip;
  }

  .mcp-app-header {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    min-block-size: 2.25rem;
    padding-inline: var(--sp-3);
    border-block-end: 1px solid var(--border-faint);
    font-family: var(--font-mono);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }

  .mcp-app-body {
    padding: var(--sp-3);
  }

  .notice-row {
    display: flex;
    align-items: flex-start;
    gap: var(--sp-2);
    padding: var(--sp-2) var(--sp-3);
    border-radius: var(--r-md);
    background: var(--accent-surface);
    color: var(--text);
    font-size: var(--text-sm);
  }

  .notice-row[data-level='warning'] {
    background: var(--warning-surface);
  }

  .notice-row[data-level='error'] {
    background: var(--error-surface);
  }

  .notice-icon {
    display: grid;
    place-items: center;
    margin-block-start: 2px;
    color: var(--accent-text);
  }

  .notice-icon[data-level='warning'] {
    color: var(--warn-text);
  }

  .notice-icon[data-level='error'] {
    color: var(--err-text);
  }

  .working-tail {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-2);
    padding-block: var(--sp-1);
    font-size: var(--text-sm);
    color: var(--text-muted);
  }

  .working-spinner {
    display: grid;
    place-items: center;
    color: var(--accent);
  }

  .working-elapsed {
    font-size: var(--text-xs);
    color: var(--text-faint);
  }

  .jump-latest-btn {
    position: absolute;
    inset-inline: 0;
    margin-inline: auto;
    inline-size: fit-content;
    inset-block-end: var(--sp-1h);
    z-index: 6;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--sp-1);
    min-inline-size: 2rem;
    min-block-size: 1.75rem;
    block-size: 1.75rem;
    padding-inline: var(--sp-2);
    border-radius: var(--r-full);
    border: 1px solid var(--border-faint);
    background: color-mix(in oklab, var(--surface-overlay) 82%, transparent);
    backdrop-filter: blur(8px);
    -webkit-backdrop-filter: blur(8px);
    color: var(--text-muted);
    font-size: var(--text-2xs);
    font-weight: 500;
    box-shadow: var(--shadow-float);
    cursor: pointer;
    transition:
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out),
      color var(--dur-1) var(--ease-out),
      scale var(--dur-1) var(--ease-out);
  }

  @media (pointer: coarse) {
    .jump-latest-btn::after {
      content: '';
      position: absolute;
      inset-block: -8px;
      inset-inline: -6px;
    }
  }
  @container workspace (inline-size >= 48rem) {
    .jump-latest-btn {
      inset-inline-start: auto;
      inset-inline-end: max(var(--sp-2h), calc((100% - var(--content-max)) / 2 - 2.75rem));
      margin-inline: 0;
      inline-size: 2rem;
      block-size: 2rem;
      padding-inline: 0;
    }

    .jump-latest-label {
      display: none;
    }
  }

  /* Left-edge turn minimap scrubber (only shown when the left gutter has room). */
  .turn-minimap {
    display: none;
    scroll-target-group: auto;
  }

  @container workspace (inline-size >= 53rem) {
    .turn-minimap {
      position: absolute;
      inset-inline-start: max(var(--sp-2h), calc((100% - var(--content-max)) / 2 - 3.25rem));
      inset-block-start: 50%;
      translate: 0 -50%;
      z-index: 5;
      display: flex;
      flex-direction: column;
      align-items: flex-start;
      gap: 2px;
      max-block-size: 62%;
      overflow-y: auto;
      padding: var(--sp-1) var(--sp-1);
      scrollbar-width: none;
    }

    .turn-minimap::-webkit-scrollbar {
      display: none;
    }
  }

  .turn-tick {
    display: inline-flex;
    align-items: center;
    justify-content: flex-start;
    inline-size: 1.5rem;
    min-inline-size: 1.5rem;
    block-size: 0.75rem;
    min-block-size: 0.75rem;
    padding: 0 2px;
    border-radius: var(--r-xs);
    text-decoration: none;
    color: var(--icon-muted);
    transition: color var(--dur-1) var(--ease-out);
  }

  .turn-tick-bar {
    display: block;
    inline-size: 0.55rem;
    block-size: 2px;
    border-radius: var(--r-full);
    background: currentColor;
    opacity: 0.45;
    transition:
      inline-size var(--dur-1) var(--ease-out),
      opacity var(--dur-1) var(--ease-out),
      background-color var(--dur-1) var(--ease-out);
  }

  .turn-tick:is(:target-current, .target-current) .turn-tick-bar {
    inline-size: 1.1rem;
    opacity: 1;
    background: var(--accent);
  }

  @media (hover: hover) {
    .turn-tick:hover .turn-tick-bar {
      inline-size: 1rem;
      opacity: 0.9;
      background: var(--text);
    }

    .turn-tick:is(:target-current, .target-current):hover .turn-tick-bar {
      inline-size: 1.15rem;
      background: var(--accent);
    }
  }

  .turn-tick:focus-visible {
    outline: 2px solid var(--ring);
    outline-offset: 1px;
  }

  .turn-tick:focus-visible .turn-tick-bar {
    inline-size: 1.1rem;
    opacity: 1;
  }

  .timeline-row-anchor:focus {
    outline: none;
  }

  /* Never show jump-to-latest over a composer autocomplete/menu popover or while keyboard is up. */
  :global(.workspace-column:has(.slash-popover, [popover]:popover-open)) .jump-latest-btn,
  :global(:root[data-keyboard-open='true']) .jump-latest-btn,
  :global(:root[data-vv-pinned='true']) .jump-latest-btn {
    display: none;
  }

  @media (hover: hover) {
    .jump-latest-btn:hover {
      background: var(--surface-raised);
      border-color: var(--border);
      color: var(--text);
    }
  }

  .jump-latest-btn:active {
    background: var(--wash-press);
    border-color: var(--border-strong);
  }

  @media (prefers-reduced-motion: no-preference) {
    .jump-latest-btn:active {
      scale: 0.94;
    }
  }

  .timeline-row-anchor {
    display: block;
    min-inline-size: 0;
  }

  .promoted-pill {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    max-inline-size: 100%;
    padding: 0.35rem 0.7rem;
    border-radius: var(--r-full);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--text);
    font-size: var(--text-xs);
    cursor: pointer;
    transition: border-color var(--dur-1), background var(--dur-1);
  }

  @media (hover: hover) {
    .promoted-pill:hover:not(.retired) {
      border-color: var(--accent);
      background: color-mix(in srgb, var(--accent) 8%, var(--surface));
    }
  }

  .promoted-pill:active:not(.retired) {
    border-color: var(--accent);
    background: var(--wash-press);
  }

  .promoted-pill.retired {
    cursor: default;
    color: var(--text-muted);
    border-style: dashed;
    background: transparent;
  }

  .promoted-pill-title {
    font-weight: 600;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .promoted-pill-sep {
    opacity: 0.5;
  }

  .promoted-pill-meta {
    color: var(--text-muted);
    white-space: nowrap;
  }

  .earlier-cards-group {
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface);
    overflow: clip;
  }

  .earlier-cards-summary {
    display: flex;
    align-items: center;
    gap: 0.45rem;
    padding: 0.5rem 0.75rem;
    font-size: var(--text-xs);
    font-weight: 600;
    color: var(--text-muted);
    cursor: pointer;
  }

  .earlier-cards-body {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
    padding: var(--sp-3);
    border-block-start: 1px solid var(--border-faint);
  }

  .surface-action-chip {
    display: inline-flex;
    align-items: center;
    gap: 0.4rem;
    padding: 0.25rem 0.65rem;
    border-radius: var(--r-full);
    background: var(--wash-hover, var(--surface));
    border: 1px solid var(--border-faint);
    color: var(--text-muted);
    font-size: var(--text-xs);
    align-self: flex-end;
  }

  .surface-action-title {
    font-weight: 500;
    color: var(--text);
  }

  .surface-action-mode {
    font-family: var(--font-mono);
    font-size: var(--text-2xs);
    padding: 0.05rem 0.35rem;
    border-radius: var(--r-full);
    background: var(--accent-surface);
    color: var(--accent-text);
  }
</style>
