<script lang="ts">
  import {
    resolveDynamicString, resolveDynamicValue, safeHref,
    type A2UIComponentDef, type A2UISurfaceState,
  } from '../../lib/a2ui';

  let { kind, comp, dataModel, basePath, itemIndex, weightStyle, a11yLabel }: {
    kind: 'Image' | 'Video' | 'AudioPlayer';
    comp: A2UIComponentDef;
    dataModel: A2UISurfaceState['dataModel'];
    basePath: string;
    itemIndex?: number;
    weightStyle?: string;
    a11yLabel?: string;
  } = $props();

  const IMAGE_FITS: Record<string, string> = {
    contain: 'contain',
    cover: 'cover',
    fill: 'fill',
    none: 'none',
    scaleDown: 'scale-down',
  };
</script>

{#if kind === 'Image'}
  {@const href = safeHref(resolveDynamicValue(comp.url, dataModel, basePath, itemIndex))}
  {@const desc = resolveDynamicString(comp.description, dataModel, basePath, itemIndex)}
  {@const rawFit = resolveDynamicString(comp.fit, dataModel, basePath, itemIndex) || 'fill'}
  {@const cssFit = IMAGE_FITS[rawFit] ?? 'fill'}
  {@const variant = resolveDynamicString(comp.variant, dataModel, basePath, itemIndex) || 'mediumFeature'}
  {#if href}
    <img
      class="a2ui-image"
      data-variant={variant}
      src={href}
      alt={desc || a11yLabel || ''}
      style="{weightStyle ?? ''}object-fit:{cssFit};"
      loading="lazy"
    />
  {/if}

{:else if kind === 'Video'}
  {@const href = safeHref(resolveDynamicValue(comp.url, dataModel, basePath, itemIndex))}
  {@const poster = safeHref(resolveDynamicValue(comp.posterUrl, dataModel, basePath, itemIndex))}
  {#if href}
    <!-- svelte-ignore a11y_media_has_caption -->
    <video class="a2ui-video" src={href} poster={poster ?? undefined} controls preload="metadata" style={weightStyle}></video>
  {/if}

{:else if kind === 'AudioPlayer'}
  {@const href = safeHref(resolveDynamicValue(comp.url, dataModel, basePath, itemIndex))}
  {@const desc = resolveDynamicString(comp.description, dataModel, basePath, itemIndex)}
  {#if href}
    <div class="a2ui-audio" style={weightStyle}>
      {#if desc}<span class="a2ui-field-label">{desc}</span>{/if}
      <audio src={href} controls preload="metadata"></audio>
    </div>
  {/if}
{/if}

<style>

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
