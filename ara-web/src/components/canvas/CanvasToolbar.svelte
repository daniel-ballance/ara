<script lang="ts">
  import type { CanvasTemplateSummary } from '../../lib/types';
  import Icon from '../Icon.svelte';
  import CanvasTemplatePicker from './CanvasTemplatePicker.svelte';

  interface Props {
    mode: 'split' | 'tabs';
    totalTileCount: number;
    templates: CanvasTemplateSummary[];
    chatVisible: boolean;
    followAgent: boolean;
    onToggleChat?: () => void;
    onToggleFollowAgent?: () => void;
    onCreatePage?: () => void;
    onResetLayout?: () => void;
    onOpenSaveTemplate?: () => void;
    onApplyTemplate?: (name: string, mode?: 'replace' | 'append' | 'new_page') => void;
    onRefreshTemplates?: () => void;
    onExitFocus?: () => void;
    onClose: () => void;
  }

  let {
    mode, totalTileCount, templates, chatVisible, followAgent, onToggleChat,
    onToggleFollowAgent, onCreatePage, onResetLayout, onOpenSaveTemplate,
    onApplyTemplate, onRefreshTemplates, onExitFocus, onClose,
  }: Props = $props();

  let tools = $state<HTMLDivElement>();
  const toolsId = $props.id();
  const chatLabel = $derived(chatVisible ? 'Hide chat' : 'Show chat');
  const hasTools = $derived(onCreatePage || onResetLayout || onOpenSaveTemplate ||
    onToggleFollowAgent || (templates.length && onApplyTemplate));
</script>

<header class="stage-header">
  <h2><Icon name="layout-dashboard" size={16} />Canvas</h2>
  {#if onExitFocus}
    <button type="button" class="action" onclick={onExitFocus} aria-label="Show all tiles" title="Show all tiles">
      <Icon name="minimize-2" size={15} /><span>All tiles</span>
    </button>
  {/if}
  {#if hasTools}
    <button type="button" class="action" popovertarget={toolsId} aria-label="Canvas tools" title="Canvas tools">
      <Icon name="wrench" size={15} /><span>Tools</span>
    </button>
    <div bind:this={tools} class="tools" popover="auto" id={toolsId}>
      {#if onCreatePage}
        <button type="button" popovertarget={toolsId} popovertargetaction="hide" onclick={onCreatePage}>
          <Icon name="plus" size={15} />New page
        </button>
      {/if}
      <CanvasTemplatePicker
        {mode} {templates} {totalTileCount} {onRefreshTemplates}
        onApplyTemplate={onApplyTemplate ? (name, applyMode) => {
          tools?.hidePopover();
          onApplyTemplate?.(name, applyMode);
        } : undefined}
      />
      {#if onOpenSaveTemplate}
        <button type="button" popovertarget={toolsId} popovertargetaction="hide" onclick={onOpenSaveTemplate}>
          <Icon name="download" size={15} />Save as template…
        </button>
      {/if}
      {#if onResetLayout}
        <button type="button" popovertarget={toolsId} popovertargetaction="hide" onclick={onResetLayout}>
          <Icon name="refresh-cw" size={15} />Let Ara arrange tiles
        </button>
      {/if}
      {#if onToggleFollowAgent}
        <label>
          <input type="checkbox" checked={followAgent} onchange={onToggleFollowAgent} />
          Follow Ara across pages
        </label>
      {/if}
    </div>
  {/if}
  {#if mode !== 'tabs'}
    {#if onToggleChat}
      <button type="button" class="action chat" onclick={onToggleChat} aria-label={chatLabel} title={chatLabel}>
        <Icon name="panel-right" size={15} /><span>{chatLabel}</span>
      </button>
    {/if}
    <button type="button" class="action" onclick={onClose} title="Close Canvas" aria-label="Close Canvas">
      <Icon name="x" size={16} />
    </button>
  {/if}
</header>

<style>
  .stage-header {
    display: flex;
    align-items: center;
    gap: 2px;
    min-block-size: var(--h-topbar);
    padding-inline: max(var(--sp-3), env(safe-area-inset-left, 0px))
      max(var(--sp-2), env(safe-area-inset-right, 0px));
    border-block-end: 1px solid var(--border-faint);
    background: var(--canvas);
  }

  h2 {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    margin: 0 auto 0 0;
    font-size: var(--text-sm);
    font-weight: 600;
  }

  .action, .tools > button, .tools > label, .tools > :global(.template-trigger) {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: var(--sp-1h);
    min-block-size: max(2rem, var(--target-size));
    min-inline-size: max(2rem, var(--target-size));
    padding-inline: var(--sp-1h);
    border: 0;
    border-radius: var(--r-md);
    background: transparent;
    color: var(--text-muted);
    font-size: var(--text-xs);
    cursor: pointer;
    white-space: nowrap;
  }

  .chat { color: var(--text); }
  .tools {
    padding: var(--sp-1);
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface-overlay);
    box-shadow: var(--shadow-modal);
    max-block-size: 80dvh;
    overflow: auto;
  }

  @supports (position-area: block-end) {
    .tools {
      inset: auto;
      margin: 4px 0 0;
      position-area: block-end span-inline-start;
      position-try-fallbacks: flip-block, flip-inline, flip-block flip-inline;
    }
  }

  .tools > button, .tools > label, .tools > :global(.template-trigger) {
    inline-size: 100%;
    justify-content: flex-start;
    gap: var(--sp-2);
    padding-inline: var(--sp-2h);
    color: var(--text);
    font-size: var(--text-sm);
  }
  input { margin: 0; inline-size: 15px; accent-color: var(--accent); }
  .action:hover, .tools > button:hover, .tools > label:hover, .tools > :global(.template-trigger:hover) {
    background: var(--wash-hover);
    color: var(--text);
  }

  @container stage (inline-size < 30rem) {
    .action:not(.chat) span { display: none; }
  }
  @container stage (inline-size < 22rem) {
    .action span, h2 :global(svg) { display: none; }
  }
</style>
