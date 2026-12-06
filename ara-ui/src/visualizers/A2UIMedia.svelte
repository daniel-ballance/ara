<script lang="ts">
  import {
    resolveDynamicString, resolveDynamicValue,
    type A2UIComponentDef, type A2UISurfaceState,
  } from '../a2ui';

  let { kind, comp, dataModel, basePath, itemIndex, weightStyle, a11yLabel, allowRemoteMedia = true }: {
    kind: 'Image' | 'Video' | 'AudioPlayer';
    comp: A2UIComponentDef;
    dataModel: A2UISurfaceState['dataModel'];
    basePath: string;
    itemIndex?: number;
    weightStyle?: string;
    a11yLabel?: string;
    allowRemoteMedia?: boolean;
  } = $props();

  function mediaUrl(raw: unknown) {
    if (typeof raw !== 'string') return null;
    const href = raw.trim().replace(/[\t\n\r]/g, '');
    if (!href) return null;
    const base = 'https://local.invalid/';
    try {
      const parsed = new URL(href, base);
      if (parsed.protocol === 'data:') return { href, remote: false };
      if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return null;
      const remote = parsed.origin !== new URL(base).origin || /^(?:https?:|[/\\]{2})/i.test(href);
      return { href, remote };
    } catch {
      return null;
    }
  }

  const src = $derived(mediaUrl(resolveDynamicValue(comp.url, dataModel, basePath, itemIndex)));
  const poster = $derived(mediaUrl(resolveDynamicValue(comp.posterUrl, dataModel, basePath, itemIndex)));

  const IMAGE_FITS: Record<string, string> = {
    contain: 'contain',
    cover: 'cover',
    fill: 'fill',
    none: 'none',
    scaleDown: 'scale-down',
  };
</script>

{#if src && !allowRemoteMedia && src.remote}
  <p class="a2ui-media-blocked muted" style={weightStyle}>Remote media blocked by console CSP</p>
{:else if src && kind === 'Image'}
  {@const desc = resolveDynamicString(comp.description, dataModel, basePath, itemIndex)}
  {@const rawFit = resolveDynamicString(comp.fit, dataModel, basePath, itemIndex) || 'fill'}
  {@const cssFit = IMAGE_FITS[rawFit] ?? 'fill'}
  {@const variant = resolveDynamicString(comp.variant, dataModel, basePath, itemIndex) || 'mediumFeature'}
  <img
    class="a2ui-image"
    data-variant={variant}
    src={src.href}
    alt={desc || a11yLabel || ''}
    style="{weightStyle ?? ''}object-fit:{cssFit};"
    loading="lazy"
  />

{:else if src && kind === 'Video'}
  <!-- svelte-ignore a11y_media_has_caption -->
  <video class="a2ui-video" src={src.href} poster={poster && (allowRemoteMedia || !poster.remote) ? poster.href : undefined} controls preload="metadata" style={weightStyle}></video>

{:else if src && kind === 'AudioPlayer'}
  {@const desc = resolveDynamicString(comp.description, dataModel, basePath, itemIndex)}
  <div class="a2ui-audio" style={weightStyle}>
    {#if desc}<span class="a2ui-field-label">{desc}</span>{/if}
    <audio src={src.href} controls preload="metadata"></audio>
  </div>
{/if}

<style>
  .a2ui-media-blocked {
    margin: 0;
    padding: var(--sp-3);
    border: 1px solid var(--border-faint);
    border-radius: var(--r-md);
    font-size: var(--text-xs);
  }

  .a2ui-image {
    display: block;
    max-inline-size: 100%;
    border-radius: var(--r-md);
  }

  .a2ui-image[data-variant='icon'] {
    inline-size: 1.5rem;
    block-size: 1.5rem;
  }

  .a2ui-image[data-variant='avatar'] {
    inline-size: 2.5rem;
    block-size: 2.5rem;
    border-radius: var(--r-full);
    object-position: center 20%;
  }

  .a2ui-image[data-variant='smallFeature'] {
    inline-size: 7.5rem;
    block-size: 7.5rem;
    object-position: center 20%;
  }

  .a2ui-image[data-variant='mediumFeature'] {
    max-block-size: 12.5rem;
  }

  .a2ui-image[data-variant='largeFeature'] {
    max-block-size: 20rem;
  }

  .a2ui-image[data-variant='header'] {
    inline-size: 100%;
    max-block-size: 14rem;
  }

  .a2ui-video {
    max-inline-size: 100%;
    border-radius: var(--r-md);
  }

  .a2ui-audio {
    display: flex;
    flex-direction: column;
    gap: var(--sp-1);
  }
</style>
