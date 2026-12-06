import type { McpBridge, McpConnectionList, McpConnectionMutation, McpServerSummary, McpServerUpsert } from '../../../shared/ipc';

export class McpConnectionsStore {
  servers = $state.raw<McpServerSummary[]>([]);
  allowStdio = $state(false);
  busy = $state(false);
  error = $state('');
  syncWarning = $state('');
  hasErrors = $derived(Boolean(this.syncWarning) || this.servers.some((server) =>
    ['error', 'failed', 'credentials_required'].includes(server.state) || server.lastError));
  private generation = 0;

  constructor(private bridge: McpBridge) {}

  reset(): void {
    this.generation++;
    this.servers = [];
    this.allowStdio = false;
    this.busy = false;
    this.error = '';
    this.syncWarning = '';
  }

  private async perform(run: () => Promise<McpConnectionList | McpConnectionMutation>): Promise<boolean> {
    if (this.busy) return false;
    const generation = this.generation;
    this.busy = true;
    this.error = '';
    try {
      const result = await run();
      if (generation !== this.generation) return false;
      this.servers = result.servers;
      this.allowStdio = result.allowStdio;
      if ('ok' in result) this.syncWarning = result.syncPending ? result.warning : '';
      return true;
    } catch (error) {
      if (generation === this.generation) {
        this.error = error instanceof Error ? error.message : 'MCP administration failed.';
      }
      return false;
    } finally {
      if (generation === this.generation) this.busy = false;
    }
  }

  refresh(): Promise<boolean> {
    return this.perform(() => this.bridge.list());
  }

  upsert(input: McpServerUpsert): Promise<boolean> {
    return this.perform(() => this.bridge.upsert(input));
  }

  remove(name: string): Promise<boolean> {
    return this.perform(() => this.bridge.remove(name));
  }

  setEnabled(server: McpServerSummary, enabled: boolean): Promise<boolean> {
    const { name, scope } = server;
    return scope !== 'runtime'
      ? this.perform(() => this.bridge.setEnabled(name, enabled, scope))
      : Promise.resolve(false);
  }

  reconnect(name?: string): Promise<boolean> {
    return this.perform(() => this.bridge.reconnect(name));
  }
}
