import { CANVAS_ACTIVITY_EVENT_NAME, CANVAS_COMMIT_EVENT_NAME, NOTICE_EVENT_NAME } from '@ara/ui/protocol';
import type { AGUIEvent } from '@ara/ui/protocol/events';
import { describe, expect, it, vi } from 'vitest';
import type { AraStreamEvent } from '../src/shared/ipc';
import { ActivityStore } from '../src/renderer/src/lib/activityStore.svelte';
import { emptyTranscript, reduceChat } from '../src/renderer/src/lib/chatReducer';
import { ChatSession } from '../src/renderer/src/lib/chatSession.svelte';
import { createMockAraBridge } from './testBridge';

describe('chat transcript reduction', () => {
  it('keeps one copy of a replayed context notice', () => {
    const event = { type: 'CUSTOM', name: NOTICE_EVENT_NAME, value: { id: 'context', text: 'Compacted context.' } };
    const state = reduceChat(reduceChat(emptyTranscript(), event), event);
    expect(state.items).toEqual([{ kind: 'notice', id: 'context', text: 'Compacted context.', level: 'info' }]);
  });

  it('reduces text and parallel tool calls and preserves reducer input', () => {
    const events: AGUIEvent[] = [
      { type: 'TEXT_MESSAGE_START', messageId: 'a' },
      { type: 'TEXT_MESSAGE_CONTENT', messageId: 'a', delta: 'First\n' },
      { type: 'TEXT_MESSAGE_CHUNK', delta: 'second' },
      { type: 'TEXT_MESSAGE_END' },
      { type: 'TOOL_CALL_START', toolCallId: 'tool1', toolCallName: 'lookup' },
      { type: 'TOOL_CALL_START', toolCallId: 'tool2', toolCallName: 'report' },
      { type: 'TOOL_CALL_ARGS', toolCallId: 'tool1', delta: '{"id":1}' },
      { type: 'TOOL_CALL_END', toolCallId: 'tool1' },
      { type: 'TOOL_CALL_RESULT', toolCallId: 'tool1', content: 'Found' },
      { type: 'TOOL_CALL_RESULT', toolCallId: 'tool2', content: '{"isError":true}' },
      { type: 'RUN_FINISHED' },
    ];
    const initial = emptyTranscript();
    const result = events.reduce(reduceChat, initial);
    expect(initial.items).toEqual([]);
    expect(result.items).toMatchObject([
      { kind: 'assistant', id: 'a', text: 'First\nsecond', done: true },
      { kind: 'tool', name: 'lookup', argsRaw: '{"id":1}', argsComplete: true, result: 'Found', status: 'done' },
      { kind: 'tool', name: 'report', status: 'error' },
    ]);
  });

  it('recovers wire messages and resolves only the matching AskUser request', () => {
    const messages = [{ id: 'u', role: 'user', content: [{ type: 'text', text: 'Hello' }] }];
    const prompt = { request_id: 'request', questions: [] };
    let state = reduceChat(emptyTranscript(), { type: 'MESSAGES_SNAPSHOT', messages });
    expect(state.items).toEqual([{ kind: 'user', id: 'u', text: 'Hello' }]);
    state = reduceChat(state, { type: 'CUSTOM', name: 'ara.ask_user', value: prompt });
    expect(state.askUser).toEqual(prompt);
    state = reduceChat(state, { type: 'CUSTOM', name: 'ara.ask_user_resolved', value: { request_id: 'other' } });
    expect(state.askUser).toEqual(prompt);
    state = reduceChat(state, { type: 'CUSTOM', name: 'ara.ask_user_resolved', value: prompt });
    expect(state.askUser).toBeNull();
    state = reduceChat(state, { type: 'RUN_ERROR', message: 'Turn failed' });
    expect(state.items.at(-1)).toMatchObject({ kind: 'notice', text: 'Turn failed', level: 'error' });
  });
});

describe('ChatSession and tile activity', () => {
  it('retries only once after stale context and cancels the active thread', async () => {
    const streams: Array<{ body: Record<string, unknown>; emit: (event: AraStreamEvent) => void }> = [];
    const request = vi.fn(async () => ({ ok: true, status: 201, data: { summary: { session_id: 'thread' } } }));
    const onStaleCoDriver = vi.fn(async () => ({ ara: { coDriver: { pageRev: 2 } } }));
    const session = new ChatSession(createMockAraBridge({
      request,
      streamChat: (body: Record<string, unknown>, emit: (event: AraStreamEvent) => void) => { streams.push({ body, emit }); return () => {}; },
    }), { onStaleCoDriver });
    await session.send('Check the view', { forwardedProps: { ara: { coDriver: { pageRev: 1 } } } });
    expect(session.threadId).toBe('thread');
    streams[0].emit({ streamId: '1', kind: 'error', status: 409, code: 'stale_page_rev' });
    await vi.waitFor(() => expect(streams).toHaveLength(2));
    expect(streams[1].body.forwardedProps).toEqual({ ara: { coDriver: { pageRev: 2 } } });
    expect(streams[1].body.messages).toEqual(streams[0].body.messages);
    streams[1].emit({ streamId: '2', kind: 'error', status: 409, code: 'stale_page_rev', error: 'Stale again' });
    expect(onStaleCoDriver).toHaveBeenCalledOnce();
    expect(session.items.map((item) => item.kind)).toEqual(['user', 'notice']);
    await session.send('Try again');
    await session.stop();
    expect(request).toHaveBeenLastCalledWith({ method: 'POST', path: '/threads/thread/cancel' });
    expect(session.streaming).toBe(false);
  });

  it('dispatches activity and commits and expires completed activity by thread, instance and call', () => {
    vi.useFakeTimers();
    const activity = new ActivityStore();
    const commit = vi.fn();
    const session = new ChatSession(createMockAraBridge(), {
      onCanvasActivity: (event) => activity.handle(event), onCanvasCommit: commit,
    });
    const base = {
      threadId: 'one', instanceId: 'tile', callId: 'first', tool: 'lookup', surfaceId: 'surface',
      pageId: 'main', actionId: 'refresh', actor: 'model',
    };
    const emit = (value: Record<string, unknown>) => session.handleEvent({ type: 'CUSTOM', name: CANVAS_ACTIVITY_EVENT_NAME, value });
    try {
      emit({ ...base, phase: 'running' });
      emit({ ...base, phase: 'failed', threadId: 'two' });
      expect(activity.forTile('tile', ['one'])?.phase).toBe('running');
      expect(activity.forTile('tile', ['two'])?.phase).toBe('failed');
      emit({ ...base, phase: 'completed' });
      expect(activity.forTile('tile', ['one'])?.phase).toBe('completed');
      vi.advanceTimersByTime(4_000);
      expect(activity.forTile('tile', ['one'])).toBeUndefined();
      expect(activity.forTile('tile', ['two'])?.phase).toBe('failed');
      session.handleEvent({ type: 'CUSTOM', name: CANVAS_COMMIT_EVENT_NAME, value: { threadId: 'one', canvasRev: 2 } });
      expect(commit).toHaveBeenCalledWith({ threadId: 'one', canvasRev: 2 });
    } finally {
      activity.destroy();
      vi.useRealTimers();
    }
  });
});

it('resumes an active run after snapshot hydration and observes a journal-delivered answer', async () => {
  const subscriptions = new Map<string, (event: AraStreamEvent) => void>();
  const unsubscribed = vi.fn();
  const bridge = createMockAraBridge({
    request: async () => ({ ok: true, status: 200, data: {
      threadId: 'active', activeRunId: 'turn', runtimeId: 'runtime', lastSeq: 10,
      snapshot: { type: 'MESSAGES_SNAPSHOT', messages: [{ id: 'u1', role: 'user', content: 'Earlier' }] },
      liveEvents: [{ type: 'CUSTOM', name: 'ara.user.submitted', value: { messageId: 'u2', content: 'Current' } }],
      pendingAskUser: { request_id: 'question', questions: [] },
    } }),
    subscribe: (path: string, emit: (event: AraStreamEvent) => void) => {
      subscriptions.set(path, emit);
      return unsubscribed;
    },
  });
  const session = new ChatSession(bridge);
  await session.hydrateFromSnapshot('active');
  expect(session.items).toMatchObject([{ text: 'Earlier' }, { text: 'Current' }]);
  expect(session.askUser?.request_id).toBe('question');
  expect(session.streaming).toBe(true);
  const listener = subscriptions.get('/threads/active/events?after=10&runtimeId=runtime')!;
  const emit = (data: AGUIEvent) => listener({ streamId: 'active', kind: 'event', data });
  emit({ type: 'CUSTOM', seq: 11, name: 'ara.ask_user_resolved', value: { request_id: 'question' } });
  emit({ type: 'TEXT_MESSAGE_CONTENT', seq: 12, messageId: 'a', delta: 'Answered' });
  emit({ type: 'RUN_FINISHED', seq: 13, runId: 'turn' });
  expect(session.askUser).toBeNull();
  expect(session.items.at(-1)).toMatchObject({ text: 'Answered', done: true });
  expect(session.streaming).toBe(false);
  expect(unsubscribed).toHaveBeenCalledOnce();
});
