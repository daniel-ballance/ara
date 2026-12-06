import { isPlainObject, clonePlain, resolveJsonPointer, setJsonPointer, DANGEROUS_KEYS } from './pointers';
import { safeHref, resolveDynamicValue, resolveDynamicString } from './expressions';
import { type A2UIActionMessage } from '../protocol/surface';

export type ResolvedButtonAction =
  | { kind: 'event'; message: A2UIActionMessage }
  | { kind: 'openUrl'; url: string }
  | { kind: 'dataModel'; nextDataModel: Record<string, unknown>; openUrl?: string }
  | null;

const CLIENT_DATA_ACTION_NAMES = new Set([
  'setData',
  'mergeData',
  'toggleData',
  'resetData',
  'batch',
]);

function applySingleClientCall(
  fnCall: Record<string, unknown>,
  curModel: Record<string, unknown>,
  initialDataModel: Record<string, unknown> | undefined,
  basePath: string,
  index?: number,
): { nextModel: Record<string, unknown>; changed: boolean; openUrl?: string } {
  const name = typeof fnCall['@call'] === 'string' ? fnCall['@call'] : '';
  const args = isPlainObject(fnCall.args) ? fnCall.args : {};

  if (name === 'openUrl') {
    const url = safeHref(resolveDynamicValue(args.url, curModel, basePath, index));
    return { nextModel: curModel, changed: false, ...(url ? { openUrl: url } : {}) };
  }

  if (name === 'setData' && typeof args.path === 'string' && args.path) {
    const resolvedVal = resolveDynamicValue(args.value, curModel, basePath, index);
    return {
      nextModel: setJsonPointer(curModel, args.path, resolvedVal, basePath),
      changed: true,
    };
  }

  if (name === 'toggleData' && typeof args.path === 'string' && args.path) {
    const current = resolveJsonPointer(curModel, args.path, basePath);
    return {
      nextModel: setJsonPointer(curModel, args.path, !Boolean(current), basePath),
      changed: true,
    };
  }

  if (name === 'mergeData' && isPlainObject(args.values)) {
    const resolvedEntries: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(args.values)) {
      if (DANGEROUS_KEYS.has(k)) continue;
      resolvedEntries[k] = resolveDynamicValue(v, curModel, basePath, index);
    }
    const targetPath = typeof args.path === 'string' && args.path.trim() ? args.path.trim() : '/';
    if (targetPath === '/') {
      return {
        nextModel: { ...clonePlain(curModel), ...clonePlain(resolvedEntries) },
        changed: true,
      };
    }
    const existing = resolveJsonPointer(curModel, targetPath, basePath);
    const merged = isPlainObject(existing)
      ? { ...clonePlain(existing), ...clonePlain(resolvedEntries) }
      : clonePlain(resolvedEntries);
    return {
      nextModel: setJsonPointer(curModel, targetPath, merged, basePath),
      changed: true,
    };
  }

  if (name === 'resetData') {
    const source = isPlainObject(args.values)
      ? clonePlain(args.values)
      : clonePlain(initialDataModel ?? {});
    if (Array.isArray(args.paths) && args.paths.length > 0) {
      let next = clonePlain(curModel);
      for (const rawPath of args.paths.slice(0, 64)) {
        if (typeof rawPath !== 'string' || !rawPath) continue;
        const resetVal = resolveJsonPointer(source, rawPath, basePath);
        next = setJsonPointer(next, rawPath, resetVal, basePath);
      }
      return { nextModel: next, changed: true };
    }
    return { nextModel: source, changed: true };
  }

  return { nextModel: curModel, changed: false };
}

export function resolveButtonAction(
  surfaceId: string,
  componentId: string,
  actionDef: unknown,
  dataModel: Record<string, unknown>,
  basePath = '',
  index?: number,
  initialDataModel?: Record<string, unknown>,
): ResolvedButtonAction {
  if (!isPlainObject(actionDef)) return null;

  if (isPlainObject(actionDef.event) && typeof actionDef.event.name === 'string') {
    const ev = actionDef.event;
    const actionName = String(ev.name);
    const resolvedContext: Record<string, unknown> = {};
    if (isPlainObject(ev.context)) {
      for (const [k, v] of Object.entries(ev.context)) {
        resolvedContext[k] = resolveDynamicValue(v, dataModel, basePath, index);
      }
    }
    const userMessage =
      ev.userMessage !== undefined
        ? resolveDynamicString(ev.userMessage, dataModel, basePath, index) || undefined
        : undefined;
    return {
      kind: 'event',
      message: {
        version: '1.0',
        action: {
          name: actionName,
          surfaceId,
          sourceComponentId: componentId,
          timestamp: new Date().toISOString(),
          context: resolvedContext,
          ...(userMessage ? { userMessage } : {}),
        },
      },
    };
  }

  if (isPlainObject(actionDef.functionCall) && typeof actionDef.functionCall['@call'] === 'string') {
    const callName = actionDef.functionCall['@call'];
    if (callName === 'openUrl') {
      const args = isPlainObject(actionDef.functionCall.args) ? actionDef.functionCall.args : {};
      const url = safeHref(resolveDynamicValue(args.url, dataModel, basePath, index));
      if (url) return { kind: 'openUrl', url };
      return null;
    }
    if (callName === 'batch') {
      const args = isPlainObject(actionDef.functionCall.args) ? actionDef.functionCall.args : {};
      const calls = Array.isArray(args.calls) ? args.calls.slice(0, 16) : [];
      let cur = clonePlain(dataModel);
      let anyChanged = false;
      let openUrl: string | undefined;
      for (const rawCall of calls) {
        if (!isPlainObject(rawCall) || rawCall['@call'] === 'batch') continue;
        const step = applySingleClientCall(rawCall, cur, initialDataModel, basePath, index);
        cur = step.nextModel;
        anyChanged ||= step.changed;
        if (step.openUrl) openUrl = step.openUrl;
      }
      if (anyChanged) {
        return { kind: 'dataModel', nextDataModel: cur, ...(openUrl ? { openUrl } : {}) };
      }
      if (openUrl) return { kind: 'openUrl', url: openUrl };
      return null;
    }
    if (CLIENT_DATA_ACTION_NAMES.has(callName)) {
      const step = applySingleClientCall(
        actionDef.functionCall,
        dataModel,
        initialDataModel,
        basePath,
        index,
      );
      if (step.changed) return { kind: 'dataModel', nextDataModel: step.nextModel };
    }
  }

  return null;
}
