import { describe, expect, it } from 'vitest';
import { applyAguiEvent, createReducerState, recordWireEvent } from './reducer';

describe('AG-UI transcript reducer', () => {
  it('streams reasoning, tool call, tool result, and assistant text with usage', () => {
    const state = createReducerState();
    const events = [
      { type: 'RUN_STARTED' },
      { type: 'REASONING_START', messageId: 'r1', timestamp: 1000 },
      { type: 'REASONING_MESSAGE_CONTENT', messageId: 'r1', delta: 'Let me check…' },
      { type: 'REASONING_END', messageId: 'r1', timestamp: 2500 },
      { type: 'TOOL_CALL_START', toolCallId: 'tc1', toolCallName: 'read_file' },
      { type: 'TOOL_CALL_ARGS', toolCallId: 'tc1', delta: '{"path":"Makefile"}' },
      { type: 'TOOL_CALL_END', toolCallId: 'tc1' },
      { type: 'TOOL_CALL_RESULT', toolCallId: 'tc1', content: 'all: help' },
      { type: 'TEXT_MESSAGE_START', messageId: 'm1' },
      { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm1', delta: 'Done!' },
      { type: 'TEXT_MESSAGE_END', messageId: 'm1' },
      {
        type: 'RUN_FINISHED',
        usage: { inputTokens: 1200, outputTokens: 80, totalTokens: 1280, cachedInputTokens: 900 },
      },
    ];

    for (const ev of events) {
      recordWireEvent(state, ev);
      applyAguiEvent(state, ev);
    }

    expect(state.isRunning).toBe(false);
    expect(state.items).toHaveLength(3);
    expect(state.items[0]).toMatchObject({ kind: 'reasoning', text: 'Let me check…', done: true });
    expect(state.items[1]).toMatchObject({
      kind: 'tool',
      name: 'read_file',
      result: 'all: help',
      status: 'done',
    });
    expect(state.items[2]).toMatchObject({ kind: 'assistant', text: 'Done!', done: true });
    expect(state.usage.totalTokens).toBe(1280);
    expect(state.usage.cachedInputTokens).toBe(900);
    expect(state.wireMessages).toHaveLength(3);
  });

  it('captures pending interrupts and AskUser prompts cleanly', () => {
    const state = createReducerState();
    applyAguiEvent(state, { type: 'RUN_STARTED' });
    applyAguiEvent(state, {
      type: 'CUSTOM',
      name: 'ara.ask_user',
      value: {
        request_id: 'req-1',
        questions: [{ question: 'Proceed?', options: [{ label: 'Yes' }] }],
      },
    });
    expect(state.pendingAskUser?.request_id).toBe('req-1');

    applyAguiEvent(state, { type: 'CUSTOM', name: 'ara.ask_user_resolved', value: { request_id: 'req-1' } });
    expect(state.pendingAskUser).toBeNull();

    applyAguiEvent(state, {
      type: 'RUN_FINISHED',
      outcome: {
        type: 'interrupt',
        interrupts: [{ id: 'int-1', reason: 'shell', message: 'Approve git push?' }],
      },
    });
    expect(state.pendingInterrupts).toHaveLength(1);
    expect(state.pendingInterrupts[0].id).toBe('int-1');
  });

  it('hydrates MESSAGES_SNAPSHOT and patches A2UI surfaces', () => {
    const state = createReducerState();
    applyAguiEvent(state, {
      type: 'MESSAGES_SNAPSHOT',
      messages: [
        { id: 'u1', role: 'user', content: 'Hi' },
        {
          id: 'a1',
          role: 'assistant',
          content: 'Checking',
          toolCalls: [{ id: 'tc1', type: 'function', function: { name: 'edit_file', arguments: '{}' } }],
        },
        { id: 'tr1', role: 'tool', toolCallId: 'tc1', content: 'Error: denied' },
        {
          id: 'hydrated-surf',
          role: 'activity',
          activityType: 'a2ui-surface',
          content: {
            a2ui_operations: [
              {
                version: '1.0',
                createSurface: {
                  surfaceId: 'hydrated-surf',
                  catalogId: 'https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json',
                  components: [{ id: 'root', component: 'Text', text: 'Restored!' }],
                },
              },
            ],
          },
        } as unknown as never,
      ],
    });
    expect(state.items).toHaveLength(4);
    expect(state.items[1]).toMatchObject({ kind: 'tool', status: 'error', result: 'Error: denied' });
    expect(state.items[3]).toMatchObject({ kind: 'a2ui', id: 'hydrated-surf' });

    applyAguiEvent(state, {
      type: 'ACTIVITY_SNAPSHOT',
      activityType: 'a2ui-surface',
      messageId: 'surf-1',
      replace: true,
      content: {
        a2ui_operations: [
          {
            version: '1.0',
            createSurface: {
              surfaceId: 'surf-1',
              catalogId: 'https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json',
              components: [{ id: 'root', component: 'Text', text: { '@path': '/label' } }],
              dataModel: { count: 1, label: 'Initial' },
            },
          },
        ],
      },
    });
    applyAguiEvent(state, {
      type: 'ACTIVITY_SNAPSHOT',
      activityType: 'a2ui-surface',
      messageId: 'surf-1',
      replace: false,
      content: {
        a2ui_operations: [
          {
            version: '1.0',
            updateDataModel: {
              surfaceId: 'surf-1',
              path: '/count',
              value: 2,
            },
          },
        ],
      },
    });
    const surf = state.items.find((i) => i.id === 'surf-1');
    expect(surf?.kind === 'a2ui' && surf.surface.dataModel.count).toBe(2);

    applyAguiEvent(state, {
      type: 'ACTIVITY_SNAPSHOT',
      activityType: 'a2ui-surface',
      messageId: 'surf-1',
      replace: false,
      content: {
        a2ui_operations: [
          {
            version: '1.0',
            deleteSurface: { surfaceId: 'surf-1' },
          },
        ],
      },
    });
    expect(state.items.find((i) => i.id === 'surf-1')).toBeUndefined();
  });
});
