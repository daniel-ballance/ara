<!--
  Reasoning-effort / permission-mode pill. Only the trigger ships in the entry chunk; the menu itself
  (`ComposerChoiceSheet`, lazy `menus` chunk) is fetched on press/focus and mounted on first open. No
  hover warm-up: focusing the composer reflows it under a resting pointer, which would fetch mid-typing.
-->
<script lang="ts" generics="OptionValue extends string | null">
  import { tick } from 'svelte';
  import { LatestIntent } from '../lib/latestIntent';
  import { lazyComposerChoiceSheet } from '../lib/lazyComponents';
  import Icon from './Icon.svelte';
  import LazyMount from './LazyMount.svelte';

  type FocusTarget = 'checked' | 'first' | 'last';

  interface SheetApi {
    toggle(viaKeyboard?: boolean, target?: FocusTarget): void;
    closeMenu(restoreFocus?: boolean): void;
    isOpen(): boolean;
    focusItem(target: FocusTarget): void;
  }

  interface Props {
    title: string;
    triggerId: string;
    menuId: string;
    titleId: string;
    closeLabel: string;
    label: string;
    value: OptionValue;
    options: readonly { value: OptionValue; label: string; description: string }[];
    permission?: boolean;
    disabled: boolean;
    open?: boolean;
    coarsePointer: boolean;
    onBeforeOpen: () => void;
    onSelect: (value: OptionValue) => Promise<unknown> | void;
  }

  let {
    title, triggerId, menuId, titleId, closeLabel, label, value, options,
    permission = false, disabled, open = $bindable(false), coarsePointer, onBeforeOpen, onSelect,
  }: Props = $props();
  let triggerEl: HTMLButtonElement | undefined = $state();
  let sheet: SheetApi | undefined = $state();
  let requested = $state(false);
  let openViaKeyboard = false;
  let keyboardOpenTarget: FocusTarget = 'checked';

  export function closeMenu(restoreFocus = false) {
    sheet?.closeMenu(restoreFocus);
  }

  function warmSheet() {
    lazyComposerChoiceSheet.load().catch(() => {});
  }

  interface SheetIntent {
    fn: (api: SheetApi) => void;
    viaKeyboard: boolean;
  }

  // While the sheet chunk loads, only the latest press counts (two quick clicks must not queue an
  // open-then-close), and a keyboard open only lands if the trigger still has focus.
  const deferredIntent = new LatestIntent<SheetIntent>(
    () => lazyComposerChoiceSheet.load().then(tick),
    (intent) => { if (sheet && !disabled) intent.fn(sheet); },
    (intent) => !intent.viaKeyboard || document.activeElement === triggerEl,
  );

  /** Run `fn` against the mounted sheet, mounting it first (one chunk fetch) on the very first use. */
  function withSheet(fn: (api: SheetApi) => void, viaKeyboard = false) {
    requested = true;
    if (sheet) {
      fn(sheet);
      return;
    }
    deferredIntent.request({ fn, viaKeyboard });
  }

  function handleTriggerClick() {
    const viaKeyboard = openViaKeyboard;
    const target = keyboardOpenTarget;
    openViaKeyboard = false;
    keyboardOpenTarget = 'checked';
    withSheet((api) => api.toggle(viaKeyboard, target), viaKeyboard);
  }

  function handleTriggerPointerDown() {
    openViaKeyboard = false;
    warmSheet();
  }

  function handleTriggerKeydown(event: KeyboardEvent) {
    if (event.key === 'Enter' || event.key === ' ') {
      openViaKeyboard = true;
      keyboardOpenTarget = 'checked';
      return;
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const target = event.key === 'ArrowUp' ? 'last' : 'first';
      withSheet((api) => (api.isOpen() ? api.focusItem(target) : api.toggle(true, target)), true);
    }
  }
</script>

<button
  id={triggerId}
  bind:this={triggerEl}
  type="button"
  class="btn btn-ghost btn-sm" class:effort-pill={!permission} class:perm-pill-btn={permission}
  data-custom={permission ? undefined : value !== null}
  data-mode={permission ? value : undefined}
  aria-haspopup="menu"
  aria-expanded={open}
  aria-label="{title}: {label}"
  title={permission || coarsePointer ? `${title}: ${label}` : `${title}: ${label} · Alt+E to cycle`}
  {disabled}
  onclick={handleTriggerClick}
  onpointerdown={handleTriggerPointerDown}
  onfocus={warmSheet}
  onkeydown={handleTriggerKeydown}
>
  {#if permission}{title}{:else}<Icon name="brain" size={14} />{/if}
  <span class:effort-pill-text={!permission} class:perm-pill-text={permission}>{label}</span>
  <span class="pill-chevron" aria-hidden="true"><Icon name="chevron-down" size={11} /></span>
</button>
<LazyMount component={lazyComposerChoiceSheet} when={requested}>
  {#snippet children(ComposerChoiceSheet)}
    <ComposerChoiceSheet
      bind:this={sheet} bind:open
      {title} {triggerEl} {triggerId} {menuId} {titleId} {closeLabel} {label} {value} {options}
      {permission} {disabled} {coarsePointer} {onBeforeOpen} {onSelect}
    />
  {/snippet}
</LazyMount>

<style>

  .effort-pill:active:not(:disabled),
  .perm-pill-btn:active:not(:disabled) {
    background: var(--wash-press);
    color: var(--text);
  }

  .effort-pill, .perm-pill-btn {
    min-block-size: 2.75rem;
    justify-content: flex-start;
    padding-inline: var(--sp-3);
    font-size: var(--text-sm);
    gap: var(--sp-2);
    flex-shrink: 0;
  }
  .pill-chevron { display: inline-flex; }
  .effort-pill-text, .perm-pill-text { margin-inline-start: auto; color: var(--text-muted); }

  .effort-pill { anchor-name: --ara-effort-trigger; }
  .perm-pill-btn { anchor-name: --ara-perm-trigger; }

  .effort-pill {
    min-block-size: max(2rem, var(--target-size));
    padding-inline: var(--sp-1h);
    gap: var(--sp-1);
    font-size: var(--text-xs);
    color: var(--text-muted);
  }
  .effort-pill[aria-expanded='true'] { background: var(--wash-hover); }
  .effort-pill[data-custom='true'] .effort-pill-text { color: var(--text); }
  @container workspace (inline-size < 23rem) {
    .effort-pill .pill-chevron { display: none; }
    .effort-pill:disabled :global(svg) { display: none; }
    .effort-pill:disabled { padding-inline: var(--sp-1); }
  }

  .perm-pill-btn[data-mode='read-only'] {
    color: var(--warn-text);
    background: color-mix(in oklab, var(--warn) 12%, transparent);
  }

  .perm-pill-btn[data-mode='full'] {
    color: var(--accent-text);
    background: var(--accent-surface);
  }

  @media (hover: hover) {
    .perm-pill-btn[data-mode='read-only']:hover:not(:disabled) {
      color: var(--warn-text);
      background: color-mix(in oklab, var(--warn) 20%, transparent);
    }

    .perm-pill-btn[data-mode='full']:hover:not(:disabled) {
      color: var(--accent-text);
      background: color-mix(in oklab, var(--accent) 20%, transparent);
    }
  }

  .perm-pill-btn[aria-expanded='true'] {
    background: var(--wash-hover);
    color: var(--text);
  }
</style>
