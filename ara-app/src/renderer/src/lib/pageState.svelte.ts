import type { AraAppBridge } from '../../../shared/ipc';
import { toIpcPlain } from './bridge';

interface PageStateResponse {
  pageState?: { data?: Record<string, unknown>; pageRev?: number };
}

export class PageState {
  data = $state<Record<string, unknown>>({});
  rev = $state(0);
  private path: string | null = null;
  private version = 0;
  private pending: Promise<boolean> = Promise.resolve(true);

  constructor(private bridge: AraAppBridge, private onError: (message: string) => void) {}

  reset(): void {
    this.version++;
    this.path = null;
    this.data = {};
    this.rev = 0;
    this.pending = Promise.resolve(true);
  }

  async load(moduleId: string, viewId: string): Promise<boolean> {
    const path = `/scopes/${encodeURIComponent(`mod:${moduleId}`)}/views/${encodeURIComponent(viewId)}/page-state`;
    const previousVersion = this.version;
    await this.flush();
    if (previousVersion !== this.version) return false;
    if (path !== this.path) this.reset();
    this.path = path;
    const version = this.version;
    const pending = this.pending;
    const result = await this.bridge.request<PageStateResponse>({ path });
    if (version !== this.version || !result.ok) return false;
    if (pending !== this.pending) return this.load(moduleId, viewId);
    this.data = result.data?.pageState?.data ?? {};
    this.rev = result.data?.pageState?.pageRev ?? 0;
    this.pending = Promise.resolve(true);
    return true;
  }

  patch(patch: Record<string, unknown>): Promise<boolean> {
    const path = this.path;
    if (!path) return Promise.resolve(false);
    const version = this.version;
    const body = toIpcPlain({ patch, writer: 'user' });
    this.data = {
      ...this.data,
      ...Object.fromEntries(Object.entries(patch).flatMap(([pointer, value]) => {
        const key = pointer.replace(/^\//, '');
        return key && !key.includes('/') ? [[key, value]] : [];
      })),
    };
    const job: Promise<boolean> = this.pending.then(async () => {
      if (version !== this.version) return false;
      try {
        const result = await this.bridge.request<PageStateResponse>({ method: 'PATCH', path, body });
        if (!result.ok) throw new Error(result.error || `HTTP ${result.status}`);
        if (version !== this.version) return false;
        const state = result.data?.pageState;
        if (state?.pageRev !== undefined) this.rev = state.pageRev;
        if (state?.data && job === this.pending) this.data = state.data;
        return true;
      } catch (error) {
        if (version === this.version) this.onError(`Could not update PageState: ${String(error)}`);
        return false;
      }
    });
    this.pending = job;
    return job;
  }

  async flush(): Promise<boolean> {
    const pending = this.pending;
    const ok = await pending;
    return pending === this.pending ? ok : this.flush();
  }
}
