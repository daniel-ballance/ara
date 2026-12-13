import type { CustomizationManager } from '../customizations.svelte';
import { REASONING_EFFORT_OPTIONS, formatEffortLabel } from '../format';
import type { CommandSpec } from '../types';
import type { WorkbenchStore } from './workbench.svelte';

type SlashCommandHost = Pick<WorkbenchStore, 'selectModel' | 'reasoningEffort' | 'newSession' | 'forkActiveSession' | 'reloadServerPlugins' | 'compactActiveThread' | 'exportActiveThread' | 'isolateActiveThreadWorktree' | 'startQuickWork' | 'selectReasoningEffort' | 'selectPermissionMode' | 'showToast' | 'toggleStage'>;

export async function runSlashCommand(
  host: SlashCommandHost,
  raw: string,
  coreCommands: CommandSpec[],
  customizations: Pick<CustomizationManager, 'getCommand'>,
  runCoreCommand: (command: string) => Promise<void>,
) {
  const trimmed = raw.trim();
  const parts = trimmed.slice(1).split(/\s+/);
  const cmd = (parts[0] || '').toLowerCase();
  const rest = trimmed.slice(1 + cmd.length).trim();

  if (cmd === 'new' || cmd === 'clear') {
    host.newSession();
    return;
  }
  if (cmd === 'fork') {
    await host.forkActiveSession();
    return;
  }
  if (cmd === 'reload') {
    await host.reloadServerPlugins();
    return;
  }
  if (cmd === 'compact') {
    await host.compactActiveThread(rest || null);
    return;
  }
  if (cmd === 'export') {
    const fmt = rest.toLowerCase() === 'jsonl' ? 'jsonl' : 'html';
    await host.exportActiveThread(fmt);
    return;
  }
  if (cmd === 'worktree') {
    await host.isolateActiveThreadWorktree(rest || null);
    return;
  }
  if (cmd === 'scratch') {
    await host.startQuickWork(rest || undefined);
    return;
  }
  if (cmd === 'model' && rest) {
    await host.selectModel(rest);
    return;
  }
  if (cmd === 'effort') {
    const input = rest.toLowerCase();
    const option = REASONING_EFFORT_OPTIONS.find(o => o.value === (input === 'extra' ? 'xhigh' : input));
    if (input === 'auto' || input === 'default') await host.selectReasoningEffort(null);
    else if (option) await host.selectReasoningEffort(option.value);
    else host.showToast(`Effort is ${formatEffortLabel(host.reasoningEffort)}. Use /effort ${REASONING_EFFORT_OPTIONS.map(o => o.value ?? 'default').join(' | ')}`, input ? 'warning' : 'info');
    return;
  }
  if (cmd === 'mode') {
    const m = rest.toLowerCase();
    if (m === 'auto' || m === 'full' || m === 'read-only') {
      await host.selectPermissionMode(m);
    } else {
      host.showToast('Usage: /mode auto | full | read-only', 'warning');
    }
    return;
  }

  // Core commands ALWAYS take precedence over web-registered commands.
  const slashCmd = `/${cmd}`;
  const isCoreCmd = coreCommands.some((c) => c.name.toLowerCase() === slashCmd);
  const webCmd = !isCoreCmd ? customizations.getCommand(slashCmd) : undefined;
  if (webCmd) {
    try {
      await webCmd.run(rest);
    } catch (err) {
      host.showToast(err instanceof Error ? err.message : String(err), 'error');
    }
    return;
  }

  if (cmd === 'canvas') {
    host.toggleStage();
    return;
  }

  await runCoreCommand(trimmed.slice(1));
}
