<script lang="ts">
  import { onMount, tick } from 'svelte';
  import A2UISurface from './components/A2UISurface.svelte';
  import Composer from './components/Composer.svelte';
  import InterruptCards from './components/InterruptCards.svelte';
  import ModelDialog from './components/ModelDialog.svelte';
  import SessionList from './components/SessionList.svelte';
  import SettingsDialog from './components/SettingsDialog.svelte';
  import ToolBlock from './components/ToolBlock.svelte';
  import { safeMarkdown } from './lib/markdown';
  import { store } from './lib/state.svelte';

  let modelDialogOpen = $state(false);
  let settingsDialogOpen = $state(false);
  let mobileDrawerEl: HTMLDialogElement | undefined = $state();
  let bottomSentinel: HTMLDivElement | undefined = $state();

  const STARTER_PROMPTS = [
    'Summarize the repository layout and key entry points.',
    'Run the test suite and report any failures.',
    'Show me a live A2UI status card of this workspace.',
  ];

  onMount(() => {
    store.applyThemeAttribute();
    void store.connect();
    return () => {
      store.disconnect();
    };
  });

  $effect(() => {
    // Auto-scroll gently to the newest turn/chunk as content streams.
    const count = store.items.length;
    const last = store.items[count - 1];
    const tailLen =
      last && (last.kind === 'assistant' || last.kind === 'reasoning') ? last.text.length : 0;
    if (count > 0 || tailLen > 0) {
      void tick().then(() => {
        bottomSentinel?.scrollIntoView({ behavior: 'auto', block: 'end' });
      });
    }
  });

  function openMobileDrawer() {
    if (mobileDrawerEl && !mobileDrawerEl.open) {
      mobileDrawerEl.showModal();
    }
  }

  function closeMobileDrawer() {
    if (mobileDrawerEl?.open) {
      mobileDrawerEl.close();
    }
  }

  function handleDrawerBackdropClick(event: MouseEvent) {
    if (event.target === mobileDrawerEl) {
      closeMobileDrawer();
    }
  }

  function openModelPicker() {
    modelDialogOpen = true;
    void store.loadModels();
  }

  function formatDuration(start?: number | null, end?: number | null): string | null {
    if (!start || !end || end < start) return null;
    const secs = (end - start) / 1000;
    return secs < 10 ? `${secs.toFixed(1)}s` : `${Math.round(secs)}s`;
  }

  const connectionState = $derived(
    store.isRunning
      ? 'running'
      : store.connected
        ? 'connected'
        : store.connectionError
          ? 'error'
          : 'idle',
  );
</script>

<a href="#main-content" class="skip-link">Skip to conversation</a>

<div class="app-shell">
  <aside class="desktop-sidebar" aria-label="Sessions">
    <SessionList
      idPrefix="desktop"
      sessions={store.sessions}
      activeThreadId={store.threadId}
      loading={store.sessionsLoading}
      disabled={store.isRunning}
      onNew={() => store.newSession()}
      onFork={() => void store.createFork()}
      onSelect={(id) => void store.openSession(id)}
      onDelete={(id) => void store.removeSession(id)}
      onSearch={(q) => void store.refreshSessions(q)}
    />
  </aside>

  <div class="workspace-column">
    <header class="topbar">
      <div class="topbar-group">
        <button
          type="button"
          class="btn mobile-only"
          onclick={openMobileDrawer}
          aria-label="Open sessions"
          title="Sessions"
        >
          <span aria-hidden="true">☰</span>
        </button>

        <h1 class="brand-title">
          <span
            class="status-dot"
            data-state={connectionState}
            aria-hidden="true"
          ></span>
          <span>Ara</span>
        </h1>

        <button
          type="button"
          class="btn model-trigger"
          onclick={openModelPicker}
          disabled={!store.connected || store.isRunning}
          title="Switch active model"
        >
          <span class="model-trigger-label">{store.modelLabel}</span>
          <span aria-hidden="true">▾</span>
        </button>
      </div>

      <div class="topbar-group">
        {#if store.isRunning}
          <span class="chip" data-tone="accent">Streaming…</span>
        {/if}
        <button
          type="button"
          class="btn"
          onclick={() => {
            settingsDialogOpen = true;
          }}
        >
          {store.authRequired ? 'Sign in' : 'Settings'}
        </button>
      </div>
    </header>

    <main id="main-content" class="transcript-main">
      <div class="transcript-inner">
        {#if !store.connected && store.connectionError}
          <section class="status-banner" role="alert">
            <div class="status-banner-copy">
              <h2>{store.authRequired ? 'Authentication required' : 'Disconnected'}</h2>
              <p>{store.connectionError}</p>
            </div>
            <div class="status-banner-actions">
              {#if store.authRequired}
                <button
                  type="button"
                  class="btn btn-primary"
                  onclick={() => {
                    settingsDialogOpen = true;
                  }}
                >
                  Enter Bearer token
                </button>
              {/if}
              <button type="button" class="btn" onclick={() => void store.connect()}>
                Retry
              </button>
            </div>
          </section>
        {/if}

        {#if store.items.length === 0 && store.connected}
          <section class="welcome-card" aria-label="Getting started">
            <h2>Ready to work</h2>
            <p>
              Connected to <code>ara serve</code> over AG-UI 1.0 using
              <code>{store.modelLabel}</code>. Ask a question, run code, or type
              <code>/</code> for core plugin commands.
            </p>
            <div class="starter-grid">
              {#each STARTER_PROMPTS as prompt}
                <button
                  type="button"
                  class="starter-btn"
                  disabled={store.isRunning}
                  onclick={() => void store.submitInput(prompt)}
                >
                  {prompt}
                </button>
              {/each}
            </div>
          </section>
        {/if}

        {#each store.items as item (item.id)}
          {#if item.kind === 'user'}
            <article class="turn turn-user" aria-label="Your message">
              <div class="turn-role">You</div>
              <div class="turn-user-text">{item.text}</div>
            </article>
          {:else if item.kind === 'assistant'}
            <article class="turn turn-assistant" aria-label="Ara response">
              <div class="turn-role">Ara</div>
              <div class="markdown-body" use:safeMarkdown={item.text}></div>
            </article>
          {:else if item.kind === 'reasoning'}
            {@const dur = formatDuration(item.startedAtMs, item.endedAtMs)}
            <details class="reasoning-card" open={!item.done}>
              <summary class="reasoning-summary">
                <span>{item.done ? 'Reasoning' : 'Thinking…'}</span>
                {#if dur}
                  <span class="chip" data-tone="muted">{dur}</span>
                {/if}
              </summary>
              <div class="reasoning-body">{item.text}</div>
            </details>
          {:else if item.kind === 'tool'}
            <ToolBlock
              name={item.name}
              argsRaw={item.argsRaw}
              argsComplete={item.argsComplete}
              result={item.result}
              status={item.status}
            />
          {:else if item.kind === 'a2ui'}
            <A2UISurface
              surfaceId={item.id}
              title={item.title}
              components={item.components}
              raw={item.raw}
              disabled={store.isRunning}
              onAction={(sid, aid, label, payload) =>
                void store.triggerA2UIAction(sid, aid, label, payload)}
            />
          {:else if item.kind === 'mcp-app'}
            <section class="mcp-app-card" aria-label="MCP App {item.resourceUri}">
              <div class="mcp-app-header">
                <span class="chip" data-tone="info">MCP App</span>
                <code>{item.resourceUri}</code>
              </div>
              <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
              <pre
                class="code-scroll"
                role="region"
                aria-label="MCP App output"
                tabindex="0"
              ><code>{JSON.stringify(item.result, null, 2)}</code></pre>
            </section>
          {:else if item.kind === 'notice'}
            <div class="notice-banner" data-level={item.level} role="status">
              {item.text}
            </div>
          {/if}
        {/each}

        <InterruptCards
          interrupts={store.pendingInterrupts}
          askUser={store.pendingAskUser}
          disabled={store.isRunning}
          onInterruptDecision={(decs) => void store.submitInterruptDecisions(decs)}
          onAskUserSubmit={(reqId, ans, cust, cancelled) =>
            void store.answerAskUser(reqId, ans, cust, cancelled)}
        />

        <div bind:this={bottomSentinel} class="bottom-sentinel" aria-hidden="true"></div>
      </div>
    </main>

    <footer class="composer-dock">
      <Composer
        isRunning={store.isRunning}
        connected={store.connected}
        commands={store.commands}
        statusChips={store.statusChips}
        usage={store.usage}
        contextWindow={store.contextWindow}
        onSubmit={(text) => void store.submitInput(text)}
        onCancel={() => store.cancelRun()}
      />
    </footer>
  </div>
</div>

<!-- Mobile Sessions Navigation Drawer (native modal <dialog>) -->
<dialog
  bind:this={mobileDrawerEl}
  class="drawer-dialog"
  aria-label="Sessions drawer"
  onclick={handleDrawerBackdropClick}
  onclose={() => {
    if (mobileDrawerEl) mobileDrawerEl.returnValue = '';
  }}
>
  <SessionList
    idPrefix="mobile"
    sessions={store.sessions}
    activeThreadId={store.threadId}
    loading={store.sessionsLoading}
    disabled={store.isRunning}
    onNew={() => {
      store.newSession();
      closeMobileDrawer();
    }}
    onFork={() => {
      void store.createFork();
      closeMobileDrawer();
    }}
    onSelect={(id) => {
      void store.openSession(id);
      closeMobileDrawer();
    }}
    onDelete={(id) => void store.removeSession(id)}
    onSearch={(q) => void store.refreshSessions(q)}
    onClose={closeMobileDrawer}
  />
</dialog>

<ModelDialog
  open={modelDialogOpen}
  activeModel={store.modelLabel}
  models={store.models}
  loading={store.modelsLoading}
  onClose={() => {
    modelDialogOpen = false;
  }}
  onSelect={(ref) => store.selectModel(ref)}
/>

<SettingsDialog
  open={settingsDialogOpen}
  authToken={store.authToken}
  authRequired={store.authRequired}
  theme={store.theme}
  permissionMode={store.permissionMode}
  plugins={store.plugins}
  onClose={() => {
    settingsDialogOpen = false;
  }}
  onSaveToken={(token) => {
    store.setAuthToken(token);
    void store.connect();
  }}
  onThemeChange={(choice) => store.setTheme(choice)}
  onReloadPlugins={() => void store.submitInput('/reload')}
/>

<div class="visually-hidden" aria-live="polite" aria-atomic="true">
  {store.liveAnnouncement}
</div>

<style>
  .model-trigger {
    max-inline-size: min(44vw, 22rem);
  }

  .bottom-sentinel {
    block-size: 1px;
    scroll-margin-block-end: 9.5rem;
  }

  .model-trigger-label {
    font-family: var(--font-mono);
    font-size: 0.8rem;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .status-banner {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 0.75rem;
    padding: 0.9rem 1rem;
    border-radius: var(--radius-md);
    border: 1px solid color-mix(in oklab, var(--danger) 40%, var(--border));
    background: var(--danger-soft);
  }

  .status-banner-copy h2 {
    font-size: 0.95rem;
    color: var(--danger);
  }

  .status-banner-copy p {
    margin: 0.2rem 0 0;
    font-size: 0.88rem;
  }

  .status-banner-actions {
    display: flex;
    flex-wrap: wrap;
    gap: 0.45rem;
  }

  .welcome-card {
    padding: 1.4rem 1.25rem;
    border-radius: var(--radius-lg);
    border: 1px solid var(--border);
    background: var(--surface);
    display: flex;
    flex-direction: column;
    gap: 0.7rem;
  }

  .welcome-card h2 {
    font-size: 1.15rem;
  }

  .welcome-card p {
    margin: 0;
    color: var(--fg-muted);
  }

  .starter-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(13rem, 1fr));
    gap: 0.5rem;
    margin-block-start: 0.25rem;
  }

  .starter-btn {
    padding: 0.65rem 0.8rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--bg-subtle);
    text-align: start;
    font-size: 0.85rem;
    line-height: 1.4;
    cursor: pointer;
    transition: background-color 0.14s ease, border-color 0.14s ease;
  }

  .starter-btn:hover:not(:disabled) {
    background: var(--surface-hover);
    border-color: var(--accent);
  }

  .turn {
    display: flex;
    flex-direction: column;
    gap: 0.3rem;
  }

  .turn-role {
    font-size: 0.74rem;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--fg-soft);
  }

  .turn-user {
    padding: 0.75rem 0.95rem;
    border-radius: var(--radius-md);
    background: var(--accent-soft);
    border: 1px solid color-mix(in oklab, var(--accent) 22%, var(--border));
  }

  .turn-user-text {
    white-space: pre-wrap;
    overflow-wrap: break-word;
  }

  .turn-assistant {
    padding: 0.2rem 0.1rem;
  }

  .reasoning-card {
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--bg-subtle);
    overflow: hidden;
  }

  .reasoning-summary {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 0.45rem 0.75rem;
    font-size: 0.83rem;
    font-weight: 600;
    color: var(--fg-muted);
    cursor: pointer;
    list-style: none;
    min-block-size: var(--target-size);
  }

  .reasoning-summary::-webkit-details-marker {
    display: none;
  }

  .reasoning-body {
    border-block-start: 1px solid var(--border);
    padding: 0.65rem 0.8rem;
    font-size: 0.85rem;
    color: var(--fg-muted);
    white-space: pre-wrap;
    max-block-size: 16rem;
    overflow-y: auto;
  }

  .mcp-app-card {
    border: 1px solid var(--border);
    border-radius: var(--radius-md);
    background: var(--surface);
    padding: 0.75rem 0.85rem;
    display: flex;
    flex-direction: column;
    gap: 0.55rem;
  }

  .mcp-app-header {
    display: flex;
    align-items: center;
    gap: 0.5rem;
    font-size: 0.84rem;
  }

  .notice-banner {
    padding: 0.5rem 0.8rem;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--bg-subtle);
    color: var(--fg-muted);
    font-size: 0.85rem;
  }

  .notice-banner[data-level='warning'] {
    background: var(--warning-soft);
    color: var(--warning);
    border-color: color-mix(in oklab, var(--warning) 35%, var(--border));
  }

  .notice-banner[data-level='error'] {
    background: var(--danger-soft);
    color: var(--danger);
    border-color: color-mix(in oklab, var(--danger) 35%, var(--border));
  }
</style>
