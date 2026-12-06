import { MAX_SURFACE_NODES, MAX_SURFACE_DEPTH } from '../protocol';
import { isPlainObject, normalizePointer, resolveJsonPointer } from './pointers';
import { isTemplateChildList } from './expressions';
import { type A2UISurfaceState } from '../protocol/surface';

interface ChildEntry {
  id: string;
  childBasePath: string;
  childIndex?: number;
  key: string;
}

export function resolveA2UIChildren(
  rawChildren: unknown,
  dataModel: A2UISurfaceState['dataModel'],
  basePath: string,
  itemIndex?: number,
  limit = MAX_SURFACE_NODES + 1,
): ChildEntry[] {
  if (Array.isArray(rawChildren)) {
    return rawChildren.slice(0, limit)
      .filter((id): id is string => typeof id === 'string' && id.length > 0)
      .map((id, idx) => ({ id, childBasePath: basePath, childIndex: itemIndex, key: `${id}-${idx}` }));
  }
  if (isTemplateChildList(rawChildren)) {
    const targetPath = normalizePointer(rawChildren.path, basePath);
    const collection = resolveJsonPointer(dataModel, targetPath);
    if (Array.isArray(collection)) {
      return collection.slice(0, limit).map((_item, idx) => ({
        id: rawChildren.componentId,
        childBasePath: `${targetPath === '/' ? '' : targetPath}/${idx}`,
        childIndex: idx,
        key: `${rawChildren.componentId}-${idx}`,
      }));
    }
    if (collection && typeof collection === 'object') {
      return Object.keys(collection).slice(0, limit).map((k, idx) => ({
        id: rawChildren.componentId,
        childBasePath: `${targetPath === '/' ? '' : targetPath}/${k.replace(/~/g, "~0").replace(/\//g, "~1")}`,
        childIndex: idx,
        key: `${rawChildren.componentId}-${k}`,
      }));
    }
  }
  return [];
}

/** Bound the expanded graph before mounting it, including inactive tabs and modal content. */
export function isSurfaceWithinBudget(surface: A2UISurfaceState): boolean {
  const pending = [{ id: 'root', path: '', ancestors: [] as string[] }];
  let count = 0;
  while (pending.length) {
    const { id, path, ancestors } = pending.pop()!;
    const node = Object.hasOwn(surface.components, id) ? surface.components[id] : undefined;
    if (!node || ancestors.includes(id)) continue;
    if (++count > MAX_SURFACE_NODES || ancestors.length > MAX_SURFACE_DEPTH) return false;
    const children = resolveA2UIChildren(node.children, surface.dataModel, path,
      undefined, MAX_SURFACE_NODES - count + 1);
    for (const child of [node.child, node.trigger, node.content, node.fallback]) {
      if (typeof child === 'string') children.push({ id: child, childBasePath: path, key: child });
    }
    if (Array.isArray(node.tabs)) {
      for (const tab of node.tabs.slice(0, MAX_SURFACE_NODES + 1)) {
        if (isPlainObject(tab) && typeof tab.child === 'string') {
          children.push({ id: tab.child, childBasePath: path, key: tab.child });
        }
      }
    }
    const lineage = [...ancestors, id];
    for (const child of children) {
      pending.push({ id: child.id, path: child.childBasePath, ancestors: lineage });
    }
  }
  return true;
}
