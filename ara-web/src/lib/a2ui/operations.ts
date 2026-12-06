import { BASIC_CATALOG_ID } from '../protocol';
import { isPlainObject, clonePlain, setJsonPointer, DANGEROUS_KEYS } from './pointers';
import { type A2UIComponentDef, type A2UICreateSurfacePayload, type A2UIUpdateComponentsPayload, type A2UIUpdateDataModelPayload, type A2UIDeleteSurfacePayload, type A2UISurfaceState } from '../protocol/surface';

function createComponentMap(
  source?: Record<string, A2UIComponentDef>,
): Record<string, A2UIComponentDef> {
  const map = Object.create(null) as Record<string, A2UIComponentDef>;
  if (source) {
    for (const key of Object.keys(source)) {
      if (!DANGEROUS_KEYS.has(key)) {
        map[key] = source[key];
      }
    }
  }
  return map;
}

export function createEmptySurface(
  surfaceId: string,
  catalogId: string = BASIC_CATALOG_ID,
): A2UISurfaceState {
  return {
    surfaceId,
    catalogId,
    sendDataModel: false,
    components: createComponentMap(),
    dataModel: {},
    deleted: false,
  };
}

/**
 * Convert a Canvas/inline `SurfaceRecord` A2UI v1.0 payload into the normalized
 * `A2UISurfaceState` expected by `<A2UISurface>` and `<A2UINode>`.
 */
export function surfaceRecordToA2UIState(rec: {
  surfaceId: string;
  payload: {
    kind: string;
    catalogId?: string;
    sendDataModel?: boolean;
    components?: unknown[];
    dataModel?: Record<string, unknown>;
    initialDataModel?: Record<string, unknown>;
  };
}): A2UISurfaceState {
  const catalogId =
    typeof rec.payload.catalogId === 'string' && rec.payload.catalogId
      ? rec.payload.catalogId
      : BASIC_CATALOG_ID;
  const components = createComponentMap();
  if (Array.isArray(rec.payload.components)) {
    for (const comp of rec.payload.components) {
      if (
        isPlainObject(comp) &&
        typeof comp.id === 'string' &&
        comp.id &&
        !DANGEROUS_KEYS.has(comp.id) &&
        typeof comp.component === 'string'
      ) {
        components[comp.id] = clonePlain(comp) as A2UIComponentDef;
      }
    }
  }
  const dataModel = isPlainObject(rec.payload.dataModel) ? clonePlain(rec.payload.dataModel) : {};
  const initialDataModel = isPlainObject(rec.payload.initialDataModel)
    ? clonePlain(rec.payload.initialDataModel)
    : clonePlain(dataModel);
  return {
    surfaceId: rec.surfaceId,
    catalogId,
    sendDataModel: Boolean(rec.payload.sendDataModel),
    components,
    dataModel,
    initialDataModel,
    deleted: false,
  };
}

export function applyA2UIOperations(
  prev: A2UISurfaceState | null,
  surfaceId: string,
  ops: readonly unknown[],
): A2UISurfaceState {
  let state: A2UISurfaceState = prev
    ? {
        surfaceId: prev.surfaceId,
        catalogId: prev.catalogId,
        sendDataModel: prev.sendDataModel,
        components: createComponentMap(prev.components),
        dataModel: clonePlain(prev.dataModel),
        ...(prev.initialDataModel ? { initialDataModel: clonePlain(prev.initialDataModel) } : {}),
        deleted: prev.deleted,
      }
    : createEmptySurface(surfaceId);

  for (const rawOp of ops) {
    if (!isPlainObject(rawOp)) continue;

    if (isPlainObject(rawOp.createSurface)) {
      const cs = rawOp.createSurface as unknown as A2UICreateSurfacePayload;
      if (typeof cs.surfaceId === 'string' && cs.surfaceId && cs.surfaceId !== surfaceId) {
        continue;
      }
      const cid = typeof cs.catalogId === 'string' && cs.catalogId ? cs.catalogId : BASIC_CATALOG_ID;
      // Per A2UI v1.0 spec, apply dataModel first, then components.
      const nextData = isPlainObject(cs.dataModel) ? clonePlain(cs.dataModel) : {};
      const nextComponents = createComponentMap();
      if (Array.isArray(cs.components)) {
        for (const comp of cs.components) {
          if (
            isPlainObject(comp) &&
            typeof comp.id === 'string' &&
            comp.id &&
            !DANGEROUS_KEYS.has(comp.id) &&
            typeof comp.component === 'string'
          ) {
            nextComponents[comp.id] = clonePlain(comp) as A2UIComponentDef;
          }
        }
      }
      state = {
        surfaceId,
        catalogId: cid,
        sendDataModel: Boolean(cs.sendDataModel),
        components: nextComponents,
        dataModel: nextData,
        initialDataModel: clonePlain(nextData),
        deleted: false,
      };
      continue;
    }

    if (isPlainObject(rawOp.updateComponents)) {
      if (state.deleted) continue;
      const uc = rawOp.updateComponents as unknown as A2UIUpdateComponentsPayload;
      if (typeof uc.surfaceId === 'string' && uc.surfaceId && uc.surfaceId !== surfaceId) {
        continue;
      }
      if (Array.isArray(uc.components)) {
        for (const comp of uc.components) {
          if (
            isPlainObject(comp) &&
            typeof comp.id === 'string' &&
            comp.id &&
            !DANGEROUS_KEYS.has(comp.id) &&
            typeof comp.component === 'string'
          ) {
            state.components[comp.id] = clonePlain(comp) as A2UIComponentDef;
          }
        }
      }
      continue;
    }

    if (isPlainObject(rawOp.updateDataModel)) {
      if (state.deleted) continue;
      const ud = rawOp.updateDataModel as unknown as A2UIUpdateDataModelPayload;
      if (typeof ud.surfaceId === 'string' && ud.surfaceId && ud.surfaceId !== surfaceId) {
        continue;
      }
      const path = typeof ud.path === 'string' ? ud.path : '/';
      state.dataModel = setJsonPointer(state.dataModel, path, ud.value, '', true);
      continue;
    }

    if (isPlainObject(rawOp.deleteSurface)) {
      const ds = rawOp.deleteSurface as unknown as A2UIDeleteSurfacePayload;
      if (typeof ds.surfaceId === 'string' && ds.surfaceId && ds.surfaceId !== surfaceId) {
        continue;
      }
      state.deleted = true;
      state.components = createComponentMap();
      state.dataModel = {};
      continue;
    }
  }

  return state;
}
