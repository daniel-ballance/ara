import type { OmnibarCommand } from '../components/OmnibarDialog.svelte';
import type { AraAppStore } from './appStore.svelte';

export function omnibarCommands(store: AraAppStore): OmnibarCommand[] {
  const commands: OmnibarCommand[] = [
    { id: 'chat:new', group: 'Chat', label: 'New chat', run: () => store.openNewChat() },
    { id: 'connections', group: 'Settings', label: 'Connections…', run: () => { store.connectionsOpen = true; } },
    ...store.templates.map((template) => ({
      id: `mod:${template.name}`, group: 'Module', label: template.title || template.name, hint: template.name,
      run: () => void store.openModule(template.name),
    })),
    ...(store.status?.environments ?? []).map((env) => ({
      id: `env:${env.name}`, group: 'Env', label: `Switch to ${env.label}`,
      hint: env.name === store.status?.activeEnv ? 'active' : env.serverUrl,
      run: () => void store.switchEnvironment(env.name),
    })),
    { id: 'autonomy:observe', group: 'Autonomy', label: 'Set Observe mode (read-only)', run: () => void store.setAutonomyMode('observe') },
    { id: 'autonomy:assist', group: 'Autonomy', label: 'Set Assist mode (guarded writes)', run: () => void store.setAutonomyMode('assist') },
    { id: 'audit', group: 'Audit', label: store.auditOpen ? 'Hide Audit Ledger' : 'Open Audit Ledger', run: () => store.toggleAudit() },
  ];
  if (store.workspace?.kind === 'module') {
    commands.push(
      { id: 'window:tearout', group: 'Window', label: 'Tear out active module into new window', run: () => void store.tearOutModule() },
      { id: 'layout:dashboard', group: 'Layout', label: 'Switch to Dashboard layout', run: () => store.setLayoutMode('dashboard') },
      { id: 'layout:master-detail', group: 'Layout', label: 'Switch to Master-Detail layout', run: () => store.setLayoutMode('master-detail') },
      { id: 'module:refresh', group: 'Module', label: 'Refresh active module surfaces', run: () => void store.refreshSurfaces() },
      { id: 'copilot', group: 'Copilot', label: store.copilotOpen ? 'Hide Copilot drawer' : 'Open Copilot drawer', run: () => store.toggleCopilot() },
    );
  }
  if (store.workspace?.kind === 'chat' && store.workspace.threadId && store.tiles.some((tile) => tile.exportable)) {
    commands.push({ id: 'canvas:save', group: 'Canvas', label: 'Save canvas as module…', run: () => { store.saveModuleOpen = true; } });
  }
  return commands;
}
