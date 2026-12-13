import { expect, it } from 'vitest';
import { attachmentDraft } from '../attachmentDrafts.svelte';
import { fakeServer } from './testHelpers';

const harness = fakeServer();

it('reuses an untouched chat but keeps drafts, pending files and history in their own threads', async () => {
  const store = harness.workbench;
  const first = await store.startNewThreadInProject('default');
  expect(await store.startNewThreadInProject('default')).toBe(first);
  expect(harness.server.paths.filter(p => p === '/sessions')).toHaveLength(1);
  const origin = store.activeThread;
  const upload = attachmentDraft(origin);
  upload.pending++;
  const second = await store.startNewThreadInProject('default');
  expect(second).not.toBe(first);
  upload.files = [{ id: 'a', name: 'notes.txt', kind: 'text', size: 5, mimeType: 'text/plain' }];
  upload.pending--;
  expect(attachmentDraft(store.activeThread).files).toEqual([]);
  expect(attachmentDraft(origin).files[0].name).toBe('notes.txt');
  store.composerDraft = 'Keep me';
  await store.sendPrompt('/clear');
  expect(store.threadId).not.toBe(second);
  expect(store.ensureThread('default', second).composerDraft).toBe('Keep me');
  expect(store.sessions.map(s => s.session_id)).toContain(first);
});

it('retains the active row on a running turn and resets Canvas after confirmed deletion', async () => {
  const store = harness.workbench;
  const id = await store.startNewThreadInProject('default');
  store.activeThread.isRunning = true;
  await store.removeSession(id);
  expect(harness.server.paths).not.toContain('/sessions/' + id);
  expect(store.sessions[0].session_id).toBe(id);
  store.activeThread.isRunning = false;
  store.stageOpen = true;
  store.stageMobileTab = 'canvas';
  store.stageFocusedId = 'tile';
  store.webLayout = 'canvas-first';
  await store.removeSession(id);
  expect(store.activeThreadId).not.toBe(id);
  expect(store.stageOpen).toBe(false);
  expect(store.stageFocusedId).toBeNull();
  expect(store.stageMobileTab).toBe('chat');
  expect(store.webLayout).toBe('chat-first');
});

it('keeps the current thread while finding an older conversation', async () => {
  const store = harness.workbench;
  const id = await store.startNewThreadInProject('default');
  const older = { ...store.sessions[0], session_id: 'older', title: 'Archive notes' };
  harness.fetchMock.mockResolvedValueOnce(Response.json({ sessions: [older] }));
  await store.refreshSessions('notes');
  expect(store.sessions.map(s => s.session_id)).toEqual(expect.arrayContaining([id, 'older']));
});

it('clears stale display names and effort after switching to a custom model', async () => {
  const store = harness.workbench;
  store.projectHealth = { default: {
    status: 'ok', threadId: store.threadId, model: 'test:old', modelDisplayName: 'Old',
    reasoningEffort: 'high', permissionMode: 'auto', contextWindow: 1000,
    commands: [], plugins: [], statusChips: [],
  } };
  harness.fetchMock.mockResolvedValueOnce(Response.json({
    model: 'test:custom', modelDisplayName: null, reasoningEffort: null, contextWindow: null,
  }));
  await store.sendPrompt('/model test:custom');
  expect(store.modelLabel).toBe('test:custom');
  expect(store.modelDisplayName).toBeNull();
  expect(store.reasoningEffort).toBeNull();
  expect(store.projectHealth.default.reasoningEffort).toBeNull();
  expect(store.contextWindow).toBeNull();
});

it('rejects invalid slash settings and protects settings while running', async () => {
  const store = harness.workbench;
  await store.sendPrompt('/effort unknown');
  await store.sendPrompt('/effort');
  store.activeThread.isRunning = true;
  await store.sendPrompt('/effort high');
  await store.sendPrompt('/model test:custom');
  await store.sendPrompt('/mode full');
  expect(harness.fetchMock).not.toHaveBeenCalled();
});
