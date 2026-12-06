<script lang="ts">
  import {
    resolveDynamicValue,
    type A2UIActionMessage,
    type A2UIComponentDef,
  } from '../../lib/a2ui';
  import type {
    CustomA2UIRenderer,
    CustomRendererCleanup,
    CustomRendererContext,
  } from '../../lib/customizations.svelte';

  const RESERVED_PROPS = new Set(['id', 'component', 'weight', '@accessibility', '@metadata', '@checks']);

  interface Props {
    renderer: CustomA2UIRenderer;
    comp: A2UIComponentDef;
    dataModel?: Record<string, unknown>;
    basePath?: string;
    itemIndex?: number;
    surfaceId: string;
    disabled: boolean;
    weightStyle?: string;
    a11yLabel?: string;
    a11yLive?: 'polite' | 'assertive';
    onAction: (msg: A2UIActionMessage) => void;
  }

  let {
    renderer,
    comp,
    dataModel = {},
    basePath = '',
    itemIndex,
    surfaceId,
    disabled,
    weightStyle,
    a11yLabel,
    a11yLive,
    onAction,
  }: Props = $props();

  const resolvedProps = $derived.by(() => {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(comp)) {
      if (RESERVED_PROPS.has(k)) continue;
      out[k] = resolveDynamicValue(v, dataModel, basePath, itemIndex);
    }
    return out;
  });

  interface MountCustomParams {
    renderer: CustomA2UIRenderer;
    comp: A2UIComponentDef;
    resolvedProps: Record<string, unknown>;
    surfaceId: string;
    disabled: boolean;
  }

  function makeCtx(params: MountCustomParams): CustomRendererContext {
    return {
      surfaceId: params.surfaceId,
      disabled: params.disabled,
      resolvedProps: params.resolvedProps,
      onAction: (name, context, userMessage) =>
        onAction({
          version: '1.0',
          action: {
            name,
            surfaceId: params.surfaceId,
            sourceComponentId: params.comp.id,
            timestamp: new Date().toISOString(),
            context: context ?? {},
            ...(userMessage ? { userMessage } : {}),
          },
        }),
    };
  }

  function mountCustom(node: HTMLElement, initial: MountCustomParams) {
    let cleanup: CustomRendererCleanup;
    let currentRenderer = initial.renderer;

    function runCleanup() {
      try {
        if (typeof cleanup === 'function') cleanup();
        else if (cleanup && typeof cleanup === 'object' && typeof cleanup.destroy === 'function') {
          cleanup.destroy();
        }
      } catch {
        // ignore cleanup errors from custom renderers
      }
      cleanup = undefined;
    }

    function renderFallback(err: unknown, c: A2UIComponentDef) {
      node.textContent = '';
      const msg = document.createElement('p');
      msg.className = 'a2ui-custom-error';
      msg.textContent = `Custom renderer failed: ${err instanceof Error ? err.message : String(err)}`;
      const pre = document.createElement('pre');
      pre.className = 'code-scroll';
      pre.textContent = JSON.stringify(c, null, 2);
      node.append(msg, pre);
    }

    function mount(params: MountCustomParams) {
      runCleanup();
      node.textContent = '';
      currentRenderer = params.renderer;
      try {
        cleanup = params.renderer(node, params.comp, makeCtx(params));
      } catch (err) {
        renderFallback(err, params.comp);
      }
    }

    mount(initial);

    return {
      update(next: MountCustomParams) {
        if (
          next.renderer === currentRenderer &&
          cleanup &&
          typeof cleanup === 'object' &&
          typeof cleanup.update === 'function'
        ) {
          try {
            cleanup.update(next.comp, makeCtx(next));
            return;
          } catch (err) {
            renderFallback(err, next.comp);
            return;
          }
        }
        mount(next);
      },
      destroy() {
        runCleanup();
      },
    };
  }
</script>

<div
  class="a2ui-custom-host"
  style={weightStyle}
  aria-label={a11yLabel}
  aria-live={a11yLive}
  use:mountCustom={{
    renderer,
    comp,
    resolvedProps,
    surfaceId,
    disabled,
  }}
></div>

<style>
</style>
