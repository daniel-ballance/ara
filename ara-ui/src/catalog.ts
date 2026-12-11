/**
 * Shared A2UI v1.0 UI component catalog manifests and client capability builder for `@ara/ui`.
 *
 * UI clients (`ara-web`, `ara-app`) assemble their advertised capability payload directly
 * from the component groups they actually mount, plus any runtime-registered custom
 * component schemas, so `ara-core` can tailor progressive discovery (`search_ui_components` /
 * `describe_ui_components`) to the active interface.
 */

import componentDocs from './ara/ui_catalog/components.json';
import visuals from './ara/ui_catalog/visuals.json';
import { A2UI_PROTOCOL_VERSION, ARA_CATALOG_ID, BASIC_CATALOG_ID } from './protocol';

export type UIComponentCategory =
  | 'data'
  | 'charts'
  | 'geo'
  | 'diagrams'
  | 'layout'
  | 'content'
  | 'inputs';

export type ClientKind = 'web' | 'app' | 'tui' | 'other';
export type ComponentFidelity = 'full' | 'degraded';

export interface ClientComponentRegistrationSpec {
  description?: string;
  category?: UIComponentCategory;
  props?: Record<string, Record<string, unknown>>;
  required?: string[];
  keywords?: string[];
  notes?: string;
  example?: Record<string, unknown>;
  fidelity?: ComponentFidelity;
}

export interface ClientComponentSpec extends ClientComponentRegistrationSpec {
  name: string;
}

export interface ClientUICapabilitiesPayload {
  clientId: string;
  clientKind: ClientKind;
  catalogHash: string;
  a2uiRendererCapabilities: Record<typeof A2UI_PROTOCOL_VERSION, {
    supportedCatalogIds: string[];
    inlineCatalogs?: Array<{
      catalogId: string;
      protocolVersion?: typeof A2UI_PROTOCOL_VERSION;
      components: Record<string, Record<string, unknown>>;
      $defs?: Record<string, unknown>;
    }>;
  }>;
  components: string[];
  componentSpecs?: ClientComponentSpec[];
  functions?: string[];
  features?: Record<string, boolean | string | number>;
}

/** Leaf visualizers rendered by `@ara/ui/visualizers/leaf` (`A2UIVisualLeaf.svelte`). */
export const VISUAL_LEAF_COMPONENTS = [
  'Metric',
  'SegmentedBar',
  'Table',
  'CodeBlock',
  'Chart',
  'GeoMap',
  'Diagram',
  'Image',
  'Video',
  'AudioPlayer',
] as const;

/** Form controls rendered by `@ara/ui/visualizers/form-controls` (`A2UIFormControls.svelte`). */
export const FORM_CONTROL_COMPONENTS = [
  'TextField',
  'CheckBox',
  'ChoicePicker',
  'Slider',
  'DateTimeInput',
] as const;

/** Tab & modal containers rendered by `@ara/ui/visualizers/tabs-modal` (`A2UITabsModal.svelte`). */
export const TABS_MODAL_COMPONENTS = ['Tabs', 'Modal'] as const;

/** Shared structural & interactive primitives handled by both `A2UINode` and `OperationalSurface`. */
export const SHARED_SURFACE_COMPONENTS = [
  'Show',
  'Card',
  'Column',
  'Row',
  'List',
  'Divider',
  'Text',
  'Button',
] as const;

/** Operational controls rendered by `@ara/ui/operational/host` (`A2UIOperationalHost.svelte`). */
export const OPERATIONAL_HOST_COMPONENTS = ['DataGrid', 'RecordView', 'ActionForm'] as const;

/** Transient live log tail rendered by `@ara/ui/operational/log-stream` (`A2UILogStream.svelte`). */
export const LOG_STREAM_COMPONENTS = ['LogStream'] as const;

/** Icon primitive rendered by `ara-web` (`Icon.svelte`). */
export const ICON_COMPONENTS = ['Icon'] as const;

/** Standard + Ara client-side `@call` functions evaluated by `@ara/ui/a2ui`. */
export const A2UI_CLIENT_FUNCTIONS = [
  '@index',
  'required',
  'regex',
  'length',
  'numeric',
  'email',
  'formatString',
  'formatNumber',
  'formatCurrency',
  'formatDate',
  'pluralize',
  'openUrl',
  'and',
  'or',
  'not',
  'eq',
  'neq',
  'setData',
  'mergeData',
  'toggleData',
  'resetData',
  'batch',
] as const;

/** Exact built-in component set mounted by `ara-web`'s `A2UINode.svelte`. */
export const WEB_BUILTIN_COMPONENTS: readonly string[] = [
  ...SHARED_SURFACE_COMPONENTS,
  ...ICON_COMPONENTS,
  ...VISUAL_LEAF_COMPONENTS,
  ...FORM_CONTROL_COMPONENTS,
  ...TABS_MODAL_COMPONENTS,
  ...OPERATIONAL_HOST_COMPONENTS,
];

/** Exact built-in component set mounted by `@ara/ui/operational/surface` (`ara-app`). */
export const OPERATIONAL_SURFACE_COMPONENTS: readonly string[] = [
  ...SHARED_SURFACE_COMPONENTS,
  ...VISUAL_LEAF_COMPONENTS,
  ...FORM_CONTROL_COMPONENTS,
  ...TABS_MODAL_COMPONENTS,
  ...OPERATIONAL_HOST_COMPONENTS,
  ...LOG_STREAM_COMPONENTS,
];

function stableJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableJson).join(',')}]`;
  if (value && typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>)
      .filter(([, v]) => v !== undefined)
      .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${entries.map(([k, v]) => `${JSON.stringify(k)}:${stableJson(v)}`).join(',')}}`;
  }
  return JSON.stringify(value);
}

/** Deterministic 64-bit FNV-1a hex digest for manifest deduplication across reconnects. */
export function computeCatalogHash(input: Omit<ClientUICapabilitiesPayload, 'clientId' | 'catalogHash'>): string {
  const canonical = stableJson({
    clientKind: input.clientKind,
    a2uiRendererCapabilities: input.a2uiRendererCapabilities,
    components: [...input.components].sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase())),
    componentSpecs: [...(input.componentSpecs ?? [])].sort((a, b) =>
      a.name.toLowerCase().localeCompare(b.name.toLowerCase()),
    ),
    functions: input.functions ? [...input.functions].sort() : null,
    features: input.features ?? {},
  });
  let h1 = 0x811c9dc5;
  let h2 = 0x84222325;
  for (let i = 0; i < canonical.length; i++) {
    const code = canonical.charCodeAt(i);
    h1 ^= code;
    h1 = Math.imul(h1, 0x01000193);
    h2 ^= code ^ (i & 0xff);
    h2 = Math.imul(h2, 0x01000193);
  }
  return `${(h1 >>> 0).toString(16).padStart(8, '0')}${(h2 >>> 0).toString(16).padStart(8, '0')}`;
}

export function buildClientCapabilities(input: {
  clientId: string;
  clientKind: ClientKind;
  a2uiRendererCapabilities?: ClientUICapabilitiesPayload['a2uiRendererCapabilities'];
  components: Iterable<string>;
  componentSpecs?: readonly ClientComponentSpec[];
  functions?: readonly string[];
  features?: Record<string, boolean | string | number>;
}): ClientUICapabilitiesPayload {
  const seen = new Map<string, string>();
  for (const raw of input.components) {
    const cleaned = String(raw || '').trim();
    if (!cleaned) continue;
    const key = cleaned.toLowerCase();
    if (!seen.has(key)) seen.set(key, cleaned);
  }
  const specsByLower = new Map<string, ClientComponentSpec>();
  for (const [name, doc] of Object.entries(componentDocs)) {
    if (seen.has(name.toLowerCase())) {
      specsByLower.set(name.toLowerCase(), { name, ...doc, category: doc.category as UIComponentCategory });
    }
  }
  for (const spec of input.componentSpecs ?? []) {
    const cleaned = String(spec.name || '').trim();
    if (!cleaned) continue;
    const key = cleaned.toLowerCase();
    specsByLower.set(key, { ...specsByLower.get(key), ...spec, name: cleaned });
    seen.set(key, cleaned);
  }
  const components = Array.from(seen.values());
  const componentSpecs = Array.from(specsByLower.values());
  const functions = input.functions ? Array.from(new Set(input.functions)) : undefined;
  const features = input.features && Object.keys(input.features).length ? { ...input.features } : undefined;
  const visualSchemas = Object.fromEntries(
    Object.entries(visuals.components).filter(([name]) =>
      seen.has(name.toLowerCase()) && !specsByLower.get(name.toLowerCase())?.props,
    ),
  );
  const inlineCatalogs = Object.keys(visualSchemas).length
    ? [{ catalogId: visuals.catalogId, protocolVersion: A2UI_PROTOCOL_VERSION, components: visualSchemas }]
    : [];
  const manifest = {
    clientKind: input.clientKind,
    a2uiRendererCapabilities: input.a2uiRendererCapabilities ?? {
      [A2UI_PROTOCOL_VERSION]: {
        supportedCatalogIds: [BASIC_CATALOG_ID, ARA_CATALOG_ID],
        ...(inlineCatalogs.length ? { inlineCatalogs } : {}),
      },
    },
    components,
    ...(componentSpecs.length ? { componentSpecs } : {}),
    ...(functions ? { functions } : {}),
    ...(features ? { features } : {}),
  };
  return { clientId: input.clientId, catalogHash: computeCatalogHash(manifest), ...manifest };
}
