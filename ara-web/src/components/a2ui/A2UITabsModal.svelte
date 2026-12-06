<script lang="ts">
  import type { Snippet } from 'svelte';
  import { resolveDynamicString, type A2UIComponentDef, type A2UISurfaceState } from '../../lib/a2ui';

  interface Props {
    comp: A2UIComponentDef;
    surface: A2UISurfaceState;
    uid: string;
    basePath: string;
    itemIndex?: number;
    disabled: boolean;
    a11yLabel?: string;
    weightStyle?: string;
    activeTab: number;
    renderChild: Snippet<[string]>;
  }

  let {
    comp, surface, uid, basePath, itemIndex, disabled, a11yLabel, weightStyle,
    activeTab = $bindable(), renderChild,
  }: Props = $props();
  const kind = $derived(comp.component);
  let dialogEl = $state<HTMLDialogElement | null>(null);

  function openModal() {
    if (dialogEl && !dialogEl.open) {
      dialogEl.showModal();
    }
  }

  function closeModal() {
    if (dialogEl && dialogEl.open) {
      dialogEl.close();
    }
  }

  // Fallback light-dismiss for browsers without native `<dialog closedby="any">` (Safari).
  let pressedOutsideDialog = false;
  function isOutsideDialog(e: PointerEvent, el: HTMLDialogElement): boolean {
    const r = el.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  }
  function handleDialogPointerDown(e: PointerEvent) {
    if (!dialogEl || 'closedBy' in HTMLDialogElement.prototype) return;
    pressedOutsideDialog = isOutsideDialog(e, dialogEl);
  }
  function handleDialogPointerUp(e: PointerEvent) {
    if (!dialogEl || 'closedBy' in HTMLDialogElement.prototype) return;
    if (pressedOutsideDialog && isOutsideDialog(e, dialogEl)) {
      dialogEl.close();
    }
    pressedOutsideDialog = false;
  }
</script>

{#if kind === 'Tabs'}
  {@const tabs = Array.isArray(comp.tabs) ? comp.tabs : []}
  {@const safeIdx = activeTab < tabs.length ? activeTab : 0}
  <div class="a2ui-tabs" style={weightStyle}>
    <div class="a2ui-tablist" role="tablist" aria-label={a11yLabel ?? 'Tabs'}>
      {#each tabs as tab, idx (`tab-${idx}`)}
        {@const title =
          tab && typeof tab === 'object'
            ? resolveDynamicString((tab as Record<string, unknown>).title, surface.dataModel, basePath, itemIndex)
            : `Tab ${idx + 1}`}
        <button
          type="button"
          role="tab"
          id="{uid}-tab-{idx}"
          class="a2ui-tab"
          aria-selected={idx === safeIdx}
          aria-controls={idx === safeIdx ? `${uid}-panel-${idx}` : undefined}
          tabindex={idx === safeIdx ? 0 : -1}
          onkeydown={(event) => {
            const next = {
              ArrowRight: (idx + 1) % tabs.length,
              ArrowLeft: (idx + tabs.length - 1) % tabs.length,
              Home: 0,
              End: tabs.length - 1,
            }[event.key];
            if (next === undefined) return;
            event.preventDefault();
            activeTab = next;
            document.getElementById(`${uid}-tab-${next}`)?.focus();
          }}
          onclick={() => {
            activeTab = idx;
          }}
        >
          {title}
        </button>
      {/each}
    </div>
    {#if tabs[safeIdx] && typeof tabs[safeIdx] === 'object' && typeof (tabs[safeIdx] as Record<string, unknown>).child === 'string'}
      <div
        role="tabpanel"
        id="{uid}-panel-{safeIdx}"
        aria-labelledby="{uid}-tab-{safeIdx}"
        class="a2ui-tabpanel"
      >
        {@render renderChild((tabs[safeIdx] as Record<string, unknown>).child as string)}
      </div>
    {/if}
  </div>

{:else if kind === 'Modal'}
  {@const triggerId = typeof comp.trigger === 'string' ? comp.trigger : null}
  {@const triggerComp =
    triggerId && Object.prototype.hasOwnProperty.call(surface.components, triggerId)
      ? surface.components[triggerId]
      : undefined}
  <div class="a2ui-modal-wrap" style={weightStyle}>
    {#if triggerComp?.component === 'Button'}
      <button
        type="button"
        class={resolveDynamicString(triggerComp.variant, surface.dataModel, basePath, itemIndex) === 'primary'
          ? 'btn btn-primary btn-sm a2ui-btn'
          : 'btn btn-secondary btn-sm a2ui-btn'}
        {disabled}
        onclick={openModal}
      >
        {#if typeof triggerComp.child === 'string'}
          {@render renderChild(triggerComp.child)}
        {:else}
          Open
        {/if}
      </button>
    {:else}
      <button type="button" class="btn btn-secondary btn-sm" {disabled} onclick={openModal}>
        {#if triggerId}
          {@render renderChild(triggerId)}
        {:else}
          Open
        {/if}
      </button>
    {/if}
    <dialog
      bind:this={dialogEl}
      class="a2ui-dialog"
      aria-label={a11yLabel ?? 'Details'}
      {...({ closedby: 'any' } as Record<string, string>)}
      onpointerdown={handleDialogPointerDown}
      onpointerup={handleDialogPointerUp}
    >
      <div class="a2ui-dialog-inner">
        <div class="a2ui-dialog-head">
          <button type="button" class="btn btn-ghost btn-sm" onclick={closeModal} aria-label="Close dialog">
            ✕
          </button>
        </div>
        {#if typeof comp.content === 'string'}
          {@render renderChild(comp.content)}
        {/if}
      </div>
    </dialog>
  </div>
{/if}

<style>

  .a2ui-btn :global(.a2ui-text),
  .a2ui-btn :global(.a2ui-icon) {
    color: inherit;
    font-size: inherit;
  }

  .a2ui-tabs {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }

  .a2ui-tablist {
    display: inline-flex;
    flex-wrap: wrap;
    align-self: flex-start;
    gap: 2px;
    padding: 3px;
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    background: var(--surface-raised);
  }

  .a2ui-tab {
    font: inherit;
    font-size: var(--text-xs);
    font-weight: 500;
    padding: var(--sp-1) var(--sp-2h);
    border: 1px solid transparent;
    border-radius: var(--r-sm);
    background: transparent;
    color: var(--text-muted);
    cursor: pointer;
    transition:
      color var(--dur-1) var(--ease-out),
      background-color var(--dur-1) var(--ease-out),
      border-color var(--dur-1) var(--ease-out);
  }

  .a2ui-tab:hover {
    color: var(--text);
  }

  .a2ui-tab[aria-selected='true'] {
    background: var(--surface);
    border-color: var(--border-faint);
    color: var(--text);
    font-weight: 600;
  }

  .a2ui-tabpanel {
    min-inline-size: 0;
  }

  .a2ui-dialog {
    border: 1px solid var(--border);
    border-radius: var(--r-lg);
    background: var(--surface);
    color: var(--text);
    padding: var(--sp-4);
    max-inline-size: min(36rem, 92vw);
    inline-size: 100%;
  }

  .a2ui-dialog:modal {
    overscroll-behavior: contain;
  }

  .a2ui-dialog::backdrop {
    background: rgba(0, 0, 0, 0.5);
    overflow: hidden;
    overscroll-behavior: contain;
  }

  .a2ui-dialog-inner {
    display: flex;
    flex-direction: column;
    gap: var(--sp-3);
  }

  .a2ui-dialog-head {
    display: flex;
    justify-content: flex-end;
  }
</style>
