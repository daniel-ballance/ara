<script lang="ts">
  import { store } from '../lib/state.svelte';
  import SidebarRail from './SidebarRail.svelte';

  interface Props {
    placement: 'desktop' | 'mobile';
    connectionState: 'connected' | 'running' | 'error' | 'idle';
    closeMobileDrawer: () => void;
    focusComposer: () => void;
    openAddProject: () => void;
    openSettings: () => void;
    openPalette?: () => void;
    openBots?: () => void;
  }

  let { placement, connectionState, closeMobileDrawer, focusComposer, openAddProject, openSettings, openPalette, openBots }: Props = $props();

  // Thread lifecycle wiring shared by the desktop rail and the mobile drawer.
  const sidebarLifecycle = $derived({
    lifecycleNow: store.lifecycleNow,
    autoSettleDays: store.autoSettleDays,
    layout: store.sidebarLayout,
    getRunStartedAt: (pid: string, tid: string) => store.getThreadRunStartedAt(pid, tid),
    undo: store.lifecycleUndo,
    onSettle: (pid: string, sid: string) => void store.settleThread(sid, pid),
    onUnsettle: (pid: string, sid: string) => void store.unsettleThread(sid, pid),
    onSnooze: (pid: string, sid: string, until: string) => void store.snoozeThread(sid, until, pid),
    onWake: (pid: string, sid: string) => void store.wakeThread(sid, pid),
    onMarkUnread: (pid: string, sid: string) => void store.markThreadUnread(sid, pid),
    onMarkVisited: (pid: string, sid: string) => void store.markThreadVisited(sid, pid),
    onUndo: () => store.runLifecycleUndo(),
  });
</script>

<SidebarRail
  idPrefix={placement}
  branch={placement === 'mobile' && store.projectMode === 'code' && !store.activeProject?.is_scratch
    ? store.gitBranch : null}
  projects={store.projects}
  hubEnabled={store.hubEnabled}
  activeProjectId={store.activeProjectId}
  activeThreadId={store.threadId}
  projectSessions={store.projectSessions}
  collapsedProjects={store.collapsedProjects}
  showArchived={store.showArchived}
  loading={store.sessionsLoading}
  authRequired={store.authRequired}
  {connectionState}
  getThreadStatus={(pid, tid) => store.getThreadStatus(pid, tid)}
  {...sidebarLifecycle}
  onQuickWork={() => {
    void store.startQuickWork();
    if (placement === 'mobile') closeMobileDrawer();
    focusComposer();
  }}
  onNewThreadInProject={(pid) => {
    void store.startNewThreadInProject(pid);
    if (placement === 'mobile') closeMobileDrawer();
    focusComposer();
  }}
  onSelectThread={(pid, sid) => {
    void store.openSession(sid, pid);
    if (placement === 'mobile') closeMobileDrawer();
  }}
  onRenameSession={(pid, sid, title) => void store.renameSession(sid, title, pid)}
  onTogglePin={(pid, sid) => void store.togglePinSession(sid, pid)}
  onToggleArchive={(pid, sid) => void store.toggleArchiveSession(sid, pid)}
  onDeleteSession={(pid, sid) => void store.removeSession(sid, pid)}
  onToggleProject={(pid) => store.toggleProjectExpanded(pid)}
  onAddProject={() => {
    if (placement === 'mobile') closeMobileDrawer();
    openAddProject();
  }}
  onRemoveProject={(pid) => void store.removeProjectWorkspace(pid)}
  onToggleShowArchived={() => {
    store.showArchived = !store.showArchived;
  }}
  onSearch={(q) => void store.refreshSessions(q)}
  onOpenPalette={openPalette ? () => { closeMobileDrawer(); openPalette(); } : undefined}
  onOpenSettings={() => {
    if (placement === 'mobile') closeMobileDrawer();
    openSettings();
  }}
  onOpenBots={openBots
    ? () => {
        if (placement === 'mobile') closeMobileDrawer();
        openBots();
      }
    : undefined}
  onClose={placement === 'mobile' ? closeMobileDrawer : undefined}
  onCollapse={placement === 'desktop' ? () => store.toggleSidebar() : undefined}
/>
