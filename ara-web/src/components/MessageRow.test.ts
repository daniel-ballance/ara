import { render } from 'svelte/server';
import { describe, expect, it } from 'vitest';
import MessageRow from './MessageRow.svelte';

describe('MessageRow footer actions and timestamps', () => {
  it('renders Copy, Fork, and a formatted timestamp on completed assistant responses', () => {
    const { body } = render(MessageRow, {
      props: {
        role: 'assistant',
        text: 'All tests pass.',
        done: true,
        timestamp: '2026-12-05T14:47:00.000Z',
        onFork: () => {},
      },
    });
    expect(body).toContain('aria-label="Copy markdown response"');
    expect(body).toContain('aria-label="Fork thread from this response"');
    expect(body).toContain('<time class="msg-timestamp');
    expect(body).toContain('datetime="2026-12-05T14:47:00.000Z"');
  });

  it('omits footer actions while streaming and omits invalid or synthetic timestamps', () => {
    const streaming = render(MessageRow, {
      props: {
        role: 'assistant',
        text: 'Working…',
        done: false,
        timestamp: '2026-12-05T14:47:00.000Z',
        onFork: () => {},
      },
    }).body;
    expect(streaming).not.toContain('msg-actions-assistant');

    const syntheticTs = render(MessageRow, {
      props: {
        role: 'assistant',
        text: 'Done.',
        done: true,
        timestamp: 1000,
      },
    }).body;
    expect(syntheticTs).toContain('aria-label="Copy markdown response"');
    expect(syntheticTs).not.toContain('aria-label="Fork thread from this response"');
    expect(syntheticTs).not.toContain('<time');
  });
});
