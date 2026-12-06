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
  title="{title}: {label}"
  {disabled}
  onclick={handleTriggerClick}
  onpointerdown={handleTriggerPointerDown}
  onfocus={warmSheet}
  onkeydown={handleTriggerKeydown}
>
  <Icon name={permission ? 'shield' : 'brain'} size={permission ? 12 : 13} />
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

  .pill-chevron {
    display: inline-flex;
    align-items: center;
  }

  .effort-pill,
  .perm-pill-btn {
    font-family: var(--font-sans);
    font-size: var(--text-xs);
    font-weight: 500;
    color: var(--text-muted);
    padding-inline: var(--sp-2);
    gap: 4px;
    flex-shrink: 0;
  }

  .effort-pill { anchor-name: --ara-effort-trigger; }
  .perm-pill-btn { anchor-name: --ara-perm-trigger; }

  .effort-pill[data-custom='true'] {
    color: var(--accent-text);
    background: var(--accent-surface);
  }

  @media (hover: hover) {
    .effort-pill[data-custom='true']:hover:not(:disabled) {
      color: var(--accent-text);
      background: color-mix(in oklab, var(--accent) 20%, transparent);
    }
  }

  .effort-pill[aria-expanded='true'] {
    background: var(--wash-hover);
    color: var(--text);
  }

  .effort-pill[data-custom='true'][aria-expanded='true'] {
    color: var(--accent-text);
    background: color-mix(in oklab, var(--accent) 20%, transparent);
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

  @container workspace (inline-size < 34rem) {

    .effort-pill,
    .perm-pill-btn {
      min-inline-size: 2rem;
      min-block-size: 2rem;
      block-size: 2rem;
      padding-inline: 0.35rem;
      gap: 3px;
    }

    .effort-pill .pill-chevron,
    .perm-pill-btn .pill-chevron {
      display: none;
    }
  }
  @container workspace (inline-size < 28rem) {
    .effort-pill:not([data-custom='true']) .effort-pill-text,
    .perm-pill-btn[data-mode='auto'] .perm-pill-text {
      display: none;
    }
  }
  @media (pointer: coarse) {
    .effort-pill,
    .perm-pill-btn {
      position: relative;
    }

    .effort-pill::after,
    .perm-pill-btn::after {
      content: '';
      position: absolute;
      inset-block: -6px;
      inset-inline: -3px;
    }
  }
</style>
