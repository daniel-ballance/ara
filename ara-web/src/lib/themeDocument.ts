import { BUILTIN_PRESETS } from './themePresets';
import type { CustomThemeMeta, ThemeChoice } from './types';

const COLOR_SCHEME_QUERY = '(prefers-color-scheme: dark)';

function rgbToHex(color: string): string {
  const rgb = /^rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/i.exec(color.trim());
  if (!rgb) return color.trim();
  const channels = rgb.slice(1, 4).map((n) => Math.min(255, Number(n)).toString(16).padStart(2, '0'));
  return '#' + channels.join('');
}

function canvasColors(preset: string, custom?: CustomThemeMeta): readonly [string, string] {
  const builtin = BUILTIN_PRESETS.find(({ id }) => id === preset);
  if (builtin) return builtin.canvas;
  const canvas = custom?.seeds?.['--canvas']?.trim();
  if (!canvas) return BUILTIN_PRESETS[0].canvas;
  const colors = /light-dark\(\s*([^,]+)\s*,\s*([^)]+)\s*\)/i.exec(canvas);
  return colors ? [colors[1].trim(), colors[2].trim()] : [canvas, canvas];
}

export function watchThemeColor(theme: ThemeChoice, preset: string, custom?: CustomThemeMeta): () => void {
  const media = window.matchMedia?.(COLOR_SCHEME_QUERY);
  let frame: number;
  const sync = () => {
    const head = document.head;
    const [light, dark] = canvasColors(preset, custom);
    const singleMode = custom?.modes?.length === 1 ? custom.modes[0] : null;
    const explicitMode = theme === 'system' ? singleMode : theme;
    const fallback = (explicitMode ?? (media?.matches ? 'dark' : 'light')) === 'dark' ? dark : light;
    const background = explicitMode ? getComputedStyle(document.documentElement).backgroundColor : '';
    const color = background && background !== 'rgba(0, 0, 0, 0)' && background !== 'transparent'
      ? rgbToHex(background) : fallback;
    const tags = head.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]');
    if (tags.length === 1 && !tags[0].hasAttribute('media') && tags[0].content === color) return;

    // Replace the tag to refresh browser chrome in iOS Safari and standalone Web.app.
    for (const tag of tags) tag.remove();
    const meta = document.createElement('meta');
    meta.name = 'theme-color';
    meta.content = color;
    head.appendChild(meta);
  };
  const schedule = () => {
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(sync);
  };
  schedule();
  media?.addEventListener('change', schedule);
  return () => {
    cancelAnimationFrame(frame);
    media?.removeEventListener('change', schedule);
  };
}
