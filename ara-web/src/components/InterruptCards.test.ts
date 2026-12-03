import { render } from 'svelte/server';
import { expect, it } from 'vitest';
import InterruptCards from './InterruptCards.svelte';
import type { AskUserQuestion } from '../lib/types';

it.each(['approval', 'question'])('disables both actions only while this %s is submitting', (kind) => {
  const props = {
    askUser: { request_id: 'one', approval_tool: kind === 'approval' ? 'shell' : undefined, questions: [{ question: 'Run shell?', options: [] }] },
    interrupts: [], onInterruptDecision: () => {}, onAskUserSubmit: () => {},
  };
  const html = (submittingRequestId: string) => render(InterruptCards, { props: { ...props, submittingRequestId } }).body;
  expect(html('one').match(/<button[^>]+disabled/g)).toHaveLength(2);
  expect(html('two')).not.toContain('disabled');
});

const missingDetails: { questions: AskUserQuestion[] }[] = [
  { questions: [] },
  { questions: [{ header: 'Approval', question: ' \n ', options: [] }] },
];

it.each(missingDetails)('keeps denial available when the approval details are missing (%j)', ({ questions }) => {
  const { body } = render(InterruptCards, { props: {
    askUser: { request_id: 'empty', approval_tool: 'shell', questions },
    interrupts: [], onInterruptDecision: () => {}, onAskUserSubmit: () => {},
  } });
  expect(body).toContain('Approval requested for shell');
  expect(body).toMatch(/<button[^>]+disabled[^>]*>\s*Approve/);
  expect(body.match(/<button[^>]+disabled/g)).toHaveLength(1);
});

it('exposes a named keyboard stop for approval details', () => {
  const { body } = render(InterruptCards, { props: {
    interrupts: [{ id: 'one', message: 'First' }, { id: 'two', message: 'Second' }],
    askUser: null, onInterruptDecision: () => {}, onAskUserSubmit: () => {},
  } });
  expect(body).toMatch(/<section[^>]*aria-label="Approval details"[^>]*tabindex="0"/);
  expect(body.match(/<li>/g)).toHaveLength(2);
});
