<script lang="ts">
  import type { A2UIActionMessage, A2UIComponentDef } from '../../lib/a2ui';
  import type { CustomA2UIRenderer, CustomRendererCleanup } from '../../lib/customizations.svelte';

  interface Props {
    renderer: CustomA2UIRenderer;
    comp: A2UIComponentDef;
    surfaceId: string;
    disabled: boolean;
    weightStyle?: string;
    a11yLabel?: string;
    a11yLive?: 'polite' | 'assertive';
    onAction: (msg: A2UIActionMessage) => void;
  }

  let { renderer, comp, surfaceId, disabled, weightStyle, a11yLabel, a11yLive, onAction }: Props = $props();

  interface MountCustomParams {
    renderer: CustomA2UIRenderer;
    comp: A2UIComponentDef;
    surfaceId: string;
    disabled: boolean;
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
        cleanup = params.renderer(node, params.comp, {
          surfaceId: params.surfaceId,
          disabled: params.disabled,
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
        });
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
            cleanup.update(next.comp);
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
    surfaceId,
    disabled,
  }}
></div>

<style>
</style>
