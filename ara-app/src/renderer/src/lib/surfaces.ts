import type { A2UIComponentDef, A2UISurfaceState } from '@ara/ui/a2ui';
import type { SurfaceRecord } from '@ara/ui/protocol/canvas';

export interface McpAppTileMeta {
  serverName: string;
  resourceUri: string;
}

export interface MountedTile {
  instanceId: string;
  surfaceId: string;
  title: string;
  size: 'compact' | 'normal' | 'wide';
  role: 'master' | 'detail';
  kind: 'a2ui' | 'mcp-app';
  live: boolean;
  exportable: boolean;
  replayable: boolean;
  toolSummary: string[];
  surface: A2UISurfaceState | null;
  mcpApp?: McpAppTileMeta;
}

function classifyTileRole(components: A2UIComponentDef[]): 'master' | 'detail' {
  for (const comp of components) {
    if (comp.component === 'DataGrid' || comp.component === 'Table') {
      return 'master';
    }
  }
  return 'detail';
}

export function surfaceRecordToMountedTile(rec: SurfaceRecord): MountedTile | null {
  if (rec.placement === 'removed') return null;

  if (rec.payload.kind === 'mcp-app') {
    return {
      instanceId: rec.instanceId,
      surfaceId: rec.surfaceId,
      title: rec.payload.title || rec.surfaceId,
      size: rec.size || 'normal',
      role: 'detail',
      kind: 'mcp-app',
      live: false,
      exportable: false,
      replayable: false,
      toolSummary: [],
      surface: null,
      mcpApp: {
        serverName: rec.payload.server_name,
        resourceUri: rec.payload.resource_uri,
      },
    };
  }

  if (rec.payload.kind !== 'a2ui') return null;
  const components: Record<string, A2UIComponentDef> = {};
  for (const comp of rec.payload.components) {
    if (comp && typeof comp.id === 'string') {
      components[comp.id] = comp;
    }
  }
  const dataModel =
    rec.payload.dataModel && typeof rec.payload.dataModel === 'object'
      ? structuredClone(rec.payload.dataModel)
      : {};
  const initialDataModel =
    rec.payload.initialDataModel && typeof rec.payload.initialDataModel === 'object'
      ? structuredClone(rec.payload.initialDataModel)
      : structuredClone(dataModel);

  const bindings = Object.values(rec.payload.toolBindings ?? {});
  const recipe = rec.payload.recipeBinding;
  const toolSummary = [...new Set([
    ...bindings.flatMap((binding) => [binding.tool, binding.previewTool].filter((tool): tool is string => Boolean(tool))),
    ...(recipe ? [`Recipe · ${recipe.recipe}`] : []),
  ])];
  return {
    instanceId: rec.instanceId,
    surfaceId: rec.surfaceId,
    title: rec.payload.title || rec.surfaceId,
    size: rec.size || 'normal',
    role: classifyTileRole(rec.payload.components),
    kind: 'a2ui',
    live: bindings.length > 0 || Boolean(recipe),
    exportable: rec.placement === 'canvas' && rec.ownerKind !== 'extension',
    replayable: Boolean(recipe) || bindings.some((binding) => binding.onLoad),
    toolSummary,
    surface: {
      surfaceId: rec.surfaceId,
      catalogId: rec.payload.catalogId ?? 'https://ara.dev/specification/v1_0/ara_catalog.json',
      components,
      dataModel,
      initialDataModel,
      sendDataModel: Boolean(rec.payload.sendDataModel),
      deleted: false,
    },
  };
}

export function normalizeMountedTiles(records: SurfaceRecord[], order?: string[]): MountedTile[] {
  const map = new Map<string, MountedTile>();
  for (const rec of records) {
    const tile = surfaceRecordToMountedTile(rec);
    if (tile) map.set(tile.instanceId, tile);
  }
  const ordered: MountedTile[] = [];
  if (Array.isArray(order)) {
    for (const id of order) {
      const hit = map.get(id);
      if (hit) {
        ordered.push(hit);
        map.delete(id);
      }
    }
  }
  for (const remaining of map.values()) {
    ordered.push(remaining);
  }
  return ordered;
}

export function extractLogStreamIds(tiles: MountedTile[]): string[] {
  const ids = new Set<string>();
  for (const tile of tiles) {
    if (!tile.surface) continue;
    for (const comp of Object.values(tile.surface.components)) {
      if (comp.component !== 'LogStream') continue;
      if (typeof comp.streamId === 'string' && comp.streamId.trim()) {
        ids.add(comp.streamId.trim());
      } else if (comp.streamId && typeof comp.streamId === 'object' && '@path' in comp.streamId) {
        const ptr = String((comp.streamId as Record<string, unknown>)['@path'] || '');
        const segs = ptr.replace(/^\//, '').split('/').filter(Boolean);
        let cur: unknown = tile.surface.dataModel;
        for (const seg of segs) {
          if (cur && typeof cur === 'object' && seg in (cur as Record<string, unknown>)) {
            cur = (cur as Record<string, unknown>)[seg];
          } else {
            cur = undefined;
            break;
          }
        }
        if (typeof cur === 'string' && cur.trim() && cur !== 'none') {
          ids.add(cur.trim());
        }
      }
    }
  }
  return [...ids];
}
