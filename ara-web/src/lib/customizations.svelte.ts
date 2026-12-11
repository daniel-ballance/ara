/**
 * Bearer-authenticated, project-scoped web customization loader for `ara-web`.
 *
 * Loads dynamic themes (`@layer presets`), custom CSS (`@layer customizations`),
 * and single-file ESM modules (`Blob` + `URL.revokeObjectURL`) from
 * `GET /customizations` + `GET /ext/{asset_id}`.
 *
 * Key invariants:
 *  - Immediate project-switch/disconnect disposal (`dispose()` never aborts a newly started load).
 *  - `loadGen === activeLoadGen` checked after every `await` AND inside every `AraWebAPI` method.
 *  - 401/403 `UnauthorizedError` propagates so the workbench prompts for Bearer auth.
 *  - Protected built-in A2UI kinds (`button`, `action`) can never be overridden.
 */

import type { ClientComponentRegistrationSpec, ClientComponentSpec } from '@ara/ui/catalog';
import {
  fetchCustomizationAsset,
  fetchCustomizations,
  UnauthorizedError,
  type AGUIRequestOptions,
} from './agui';
import type { A2UIComponent, AGUIEvent, CustomThemeMeta, WebAssetMeta } from './types';

const PROTECTED_A2UI_KINDS = new Set(['button', 'action', 'actionform']);

interface CustomRendererHandle {
  update?: (comp: A2UIComponent, ctx?: CustomRendererContext) => void;
  destroy?: () => void;
}

export type CustomRendererCleanup = (() => void) | CustomRendererHandle | void;

export interface CustomRendererContext {
  surfaceId: string;
  disabled: boolean;
  /** Read-only resolved prop values (all dynamic `@path` bindings evaluated against `dataModel`). */
  resolvedProps: Record<string, unknown>;
  onAction: (
    name: string,
    context?: Record<string, unknown>,
    userMessage?: string,
  ) => void;
}

export type CustomA2UIRenderer = (
  el: HTMLElement,
  comp: A2UIComponent,
  ctx: CustomRendererContext,
) => CustomRendererCleanup;

export interface WebCommandSpec {
  name: string;
  description: string;
  run: (arg: string) => void | Promise<void>;
}

export interface AraWebAPI {
  registerStarterPrompt: (prompt: string) => () => void;
  registerComponent: (
    kind: string,
    renderer: CustomA2UIRenderer,
    spec?: ClientComponentRegistrationSpec,
  ) => () => void;
  registerCommand: (
    name: string,
    opts: { description?: string; run: (arg: string) => void | Promise<void> },
  ) => () => void;
  onEvent: (handler: (ev: AGUIEvent) => void) => () => void;
  runCommand: (raw: string) => Promise<void>;
  sendPrompt: (text: string) => Promise<void>;
  toast: (text: string, tone?: 'info' | 'warning' | 'error') => void;
}

export interface CustomizationHostCallbacks {
  runCommand: (raw: string) => Promise<void>;
  sendPrompt: (text: string) => Promise<void>;
  toast: (text: string, tone?: 'info' | 'warning' | 'error') => void;
  onAuthRequired?: () => void;
  onThemesChanged?: (themes: CustomThemeMeta[]) => void;
  onComponentsChanged?: () => void;
  loadModule?: (code: string, name: string) => Promise<Record<string, unknown>>;
}

/**
 * Wrap untrusted-structure CSS cleanly inside `@layer customizations` without
 * allowing an unbalanced `}` to escape the layer block.
 */
function wrapInCustomizationsLayer(css: string): string {
  // Balance curly braces so a stray closing `}` cannot terminate `@layer customizations`.
  let depth = 0;
  let safe = '';
  for (let i = 0; i < css.length; i++) {
    const ch = css[i];
    if (ch === '{') {
      depth++;
      safe += ch;
    } else if (ch === '}') {
      if (depth > 0) {
        depth--;
        safe += ch;
      }
    } else {
      safe += ch;
    }
  }
  while (depth > 0) {
    safe += '}';
    depth--;
  }
  return `@layer customizations {\n${safe}\n}\n`;
}

export class CustomizationManager {
  starterPrompts = $state.raw<string[]>([]);
  themes = $state<CustomThemeMeta[]>([]);
  styles = $state<WebAssetMeta[]>([]);
  scripts = $state<WebAssetMeta[]>([]);
  revision = $state<string>('');
  untrusted = $state<string[]>([]);
  errors = $state<Array<{ source: string; error: string }>>([]);
  componentVersion = $state(0);
  loaded = $state(false);

  private activeProjectId: string | null = null;
  private activeLoadGen = 0;
  private fetchAbort: AbortController | null = null;
  private styleEls: HTMLStyleElement[] = [];
  private disposers: Array<() => void> = [];
  private renderers = new Map<string, CustomA2UIRenderer>();
  private componentNames = new Map<string, string>();
  private componentSpecs = new Map<string, ClientComponentSpec>();
  private commands = new Map<string, WebCommandSpec>();
  private eventListeners = new Set<(ev: AGUIEvent) => void>();
  private activatingScripts = false;
  private callbacks: CustomizationHostCallbacks;

  constructor(callbacks: CustomizationHostCallbacks) {
    this.callbacks = callbacks;
  }

  get currentProjectId(): string | null {
    return this.activeProjectId;
  }

  getRenderer(kind: string): CustomA2UIRenderer | undefined {
    const norm = kind.toLowerCase();
    if (PROTECTED_A2UI_KINDS.has(norm)) return undefined;
    return this.renderers.get(norm);
  }

  listCustomComponentNames(): string[] {
    return Array.from(this.componentNames.values());
  }

  listCustomComponentSpecs(): ClientComponentSpec[] {
    return Array.from(this.componentSpecs.values());
  }

  getCommand(name: string): WebCommandSpec | undefined {
    const norm = name.startsWith('/') ? name.toLowerCase() : `/${name.toLowerCase()}`;
    return this.commands.get(norm);
  }

  listCommands(): Array<{ name: string; description: string; source: string }> {
    return Array.from(this.commands.values()).map((c) => ({
      name: c.name,
      description: c.description,
      source: 'web',
    }));
  }

  dispatchEvent(projectId: string, ev: AGUIEvent): void {
    if (this.activeProjectId !== projectId) return;
    for (const fn of Array.from(this.eventListeners)) {
      try {
        fn(ev);
      } catch (err) {
        this.recordError('event-listener', err);
      }
    }
  }

  dispose(): void {
    this.activeLoadGen++;
    this.fetchAbort?.abort();
    this.fetchAbort = null;
    this.teardownActiveAssets();
    this.activeProjectId = null;
    this.loaded = false;
    this.revision = '';
    this.themes = [];
    this.styles = [];
    this.scripts = [];
    this.untrusted = [];
    this.errors = [];
    this.callbacks.onThemesChanged?.([]);
  }

  private teardownActiveAssets(): void {
    for (const fn of this.disposers.splice(0).reverse()) {
      try {
        fn();
      } catch {
        // ignore disposer error during teardown
      }
    }
    this.starterPrompts = [];
    this.renderers.clear();
    this.componentNames.clear();
    this.componentSpecs.clear();
    this.commands.clear();
    this.eventListeners.clear();
    for (const el of this.styleEls.splice(0)) {
      el.remove();
    }
    this.componentVersion++;
  }

  private recordError(source: string, err: unknown): void {
    const message = err instanceof Error ? err.message : String(err);
    this.errors = [...this.errors, { source, error: message }];
  }

  private injectStyle(css: string, attrName: string): void {
    if (typeof document === 'undefined' || !document.head) return;
    const style = document.createElement('style');
    style.setAttribute('data-ara-ext', attrName);
    style.textContent = css;
    document.head.appendChild(style);
    this.styleEls.push(style);
  }

  private createApi(loadGen: number, owningProjectId: string): AraWebAPI {
    const isAlive = () =>
      this.activeLoadGen === loadGen && this.activeProjectId === owningProjectId;

    return {
      registerStarterPrompt: (prompt) => {
        const text = prompt.trim();
        if (!isAlive() || !text || this.starterPrompts.includes(text)) return () => {};
        this.starterPrompts = [...this.starterPrompts, text];
        return () => {
          if (isAlive()) this.starterPrompts = this.starterPrompts.filter((entry) => entry !== text);
        };
      },
      registerComponent: (
        kind: string,
        renderer: CustomA2UIRenderer,
        spec?: ClientComponentRegistrationSpec,
      ) => {
        if (!isAlive()) return () => {};
        const displayName = String(kind || '').trim();
        const norm = displayName.toLowerCase();
        if (!norm || PROTECTED_A2UI_KINDS.has(norm)) {
          this.recordError('registerComponent', `Cannot override protected A2UI kind '${norm}'`);
          return () => {};
        }
        this.renderers.set(norm, renderer);
        this.componentNames.set(norm, displayName);
        if (spec && typeof spec === 'object') {
          this.componentSpecs.set(norm, { ...spec, name: displayName });
        } else {
          this.componentSpecs.delete(norm);
        }
        this.componentVersion++;
        if (!this.activatingScripts) this.callbacks.onComponentsChanged?.();
        return () => {
          if (this.renderers.get(norm) === renderer) {
            this.renderers.delete(norm);
            this.componentNames.delete(norm);
            this.componentSpecs.delete(norm);
            this.componentVersion++;
            if (!this.activatingScripts) this.callbacks.onComponentsChanged?.();
          }
        };
      },
      registerCommand: (name, opts) => {
        if (!isAlive()) return () => {};
        const norm = (name.startsWith('/') ? name : `/${name}`).trim().toLowerCase();
        if (!norm || norm === '/') return () => {};
        const spec: WebCommandSpec = {
          name: norm,
          description: opts.description ?? '',
          run: opts.run,
        };
        this.commands.set(norm, spec);
        return () => {
          if (this.commands.get(norm) === spec) this.commands.delete(norm);
        };
      },
      onEvent: (handler) => {
        if (!isAlive()) return () => {};
        this.eventListeners.add(handler);
        return () => {
          this.eventListeners.delete(handler);
        };
      },
      runCommand: async (raw: string) => {
        if (!isAlive()) return;
        await this.callbacks.runCommand(raw);
      },
      sendPrompt: async (text: string) => {
        if (!isAlive()) return;
        await this.callbacks.sendPrompt(text);
      },
      toast: (text, tone = 'info') => {
        if (!isAlive()) return;
        this.callbacks.toast(text, tone);
      },
    };
  }

  async loadForProject(
    projectId: string,
    opts: AGUIRequestOptions,
    options?: { force?: boolean },
  ): Promise<void> {
    const switchingProject = this.activeProjectId !== projectId;

    // Immediately dispose old project customizations on project switch before fetching!
    if (switchingProject) {
      this.fetchAbort?.abort();
      this.fetchAbort = null;
      this.teardownActiveAssets();
      this.activeProjectId = projectId;
      this.revision = '';
      this.themes = [];
      this.untrusted = [];
      this.errors = [];
      this.callbacks.onThemesChanged?.([]);
    } else {
      // Cancel any prior in-flight load for this project without tearing down active assets yet.
      this.fetchAbort?.abort();
    }

    const loadGen = ++this.activeLoadGen;
    const controller = new AbortController();
    this.fetchAbort = controller;

    let manifest;
    try {
      manifest = await fetchCustomizations(opts, controller.signal);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        this.callbacks.onAuthRequired?.();
        throw err;
      }
      if (controller.signal.aborted || loadGen !== this.activeLoadGen) return;
      // Older server without `/customizations`: ignore 404 silently.
      return;
    }

    if (controller.signal.aborted || loadGen !== this.activeLoadGen) return;
    if (!options?.force && !switchingProject && manifest.revision && manifest.revision === this.revision) {
      return;
    }

    // Fetch all CSS and ESM script sources before swapping DOM styles & scripts.
    const fetchedStyles: Array<{ name: string; css: string }> = [];
    const fetchedScripts: Array<{ name: string; code: string }> = [];
    const loadErrors: Array<{ source: string; error: string }> = [];

    for (const styleAsset of manifest.styles ?? []) {
      try {
        const css = await fetchCustomizationAsset(opts, styleAsset.url, controller.signal);
        if (controller.signal.aborted || loadGen !== this.activeLoadGen) return;
        fetchedStyles.push({ name: styleAsset.name, css });
      } catch (err) {
        if (err instanceof UnauthorizedError) {
          this.callbacks.onAuthRequired?.();
          throw err;
        }
        if (controller.signal.aborted || loadGen !== this.activeLoadGen) return;
        loadErrors.push({ source: styleAsset.name, error: err instanceof Error ? err.message : String(err) });
      }
    }

    for (const scriptAsset of manifest.scripts ?? []) {
      try {
        const code = await fetchCustomizationAsset(opts, scriptAsset.url, controller.signal);
        if (controller.signal.aborted || loadGen !== this.activeLoadGen) return;
        fetchedScripts.push({ name: scriptAsset.name, code });
      } catch (err) {
        if (err instanceof UnauthorizedError) {
          this.callbacks.onAuthRequired?.();
          throw err;
        }
        if (controller.signal.aborted || loadGen !== this.activeLoadGen) return;
        loadErrors.push({ source: scriptAsset.name, error: err instanceof Error ? err.message : String(err) });
      }
    }

    if (controller.signal.aborted || loadGen !== this.activeLoadGen) return;

    // Atomically replace active styles & scripts (WITHOUT aborting `controller`!).
    this.teardownActiveAssets();
    this.activeProjectId = projectId;
    this.loaded = true;
    this.revision = manifest.revision ?? '';
    this.themes = Array.isArray(manifest.themes) ? manifest.themes : [];
    this.styles = Array.isArray(manifest.styles) ? manifest.styles : [];
    this.scripts = Array.isArray(manifest.scripts) ? manifest.scripts : [];
    this.untrusted = Array.isArray(manifest.untrusted) ? manifest.untrusted : [];
    this.errors = loadErrors;

    // 1. Inject validated dynamic theme `@layer presets` CSS.
    for (const theme of this.themes) {
      if (theme.css) {
        this.injectStyle(theme.css, `theme:${theme.id}`);
      }
    }
    this.callbacks.onThemesChanged?.(this.themes);

    // 2. Inject custom CSS wrapped safely inside `@layer customizations`.
    for (const style of fetchedStyles) {
      this.injectStyle(wrapInCustomizationsLayer(style.css), `style:${style.name}`);
    }

    // 3. Load and activate single-file ESM modules via Blob URL + immediate revoke.
    const api = this.createApi(loadGen, projectId);
    this.activatingScripts = true;
    try {
      for (const script of fetchedScripts) {
        if (controller.signal.aborted || loadGen !== this.activeLoadGen) return;
        let blobUrl: string | null = null;
        try {
          let mod: {
            activate?: (a: AraWebAPI) => unknown;
            default?: (a: AraWebAPI) => unknown;
            deactivate?: () => void;
          };
          if (this.callbacks.loadModule) {
            mod = (await this.callbacks.loadModule(script.code, script.name)) as typeof mod;
          } else {
            const blob = new Blob([`${script.code}\n//# sourceURL=ara-ext/${script.name}.js`], {
              type: 'text/javascript',
            });
            blobUrl = URL.createObjectURL(blob);
            mod = (await import(/* @vite-ignore */ blobUrl)) as typeof mod;
          }
          if (controller.signal.aborted || loadGen !== this.activeLoadGen) return;
          const activateFn = typeof mod.activate === 'function' ? mod.activate : typeof mod.default === 'function' ? mod.default : null;
          if (activateFn) {
            const maybeDispose = await activateFn(api);
            if (controller.signal.aborted || loadGen !== this.activeLoadGen) {
              if (typeof maybeDispose === 'function') {
                try {
                  (maybeDispose as () => void)();
                } catch {
                  // ignore
                }
              } else if (typeof mod.deactivate === 'function') {
                try {
                  mod.deactivate();
                } catch {
                  // ignore
                }
              }
              return;
            }
            if (typeof maybeDispose === 'function') {
              this.disposers.push(maybeDispose as () => void);
            } else if (typeof mod.deactivate === 'function') {
              this.disposers.push(() => mod.deactivate?.());
            }
          }
        } catch (err) {
          if (controller.signal.aborted || loadGen !== this.activeLoadGen) return;
          this.recordError(`script:${script.name}`, err);
        } finally {
          if (blobUrl) URL.revokeObjectURL(blobUrl);
        }
      }
    } finally {
      this.activatingScripts = false;
    }
  }
}
