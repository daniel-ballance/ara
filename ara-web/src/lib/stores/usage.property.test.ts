import fc from 'fast-check';
import { expect, it } from 'vitest';
import { applyAguiEvent, createReducerState } from './reducer';
import { accumulateUsage } from './usage';

it('sums per-model usage once and keeps reasoning within output tokens', () => {
  const count = fc.integer({ min: 0, max: 1_000_000 });
  const model = fc.record({ inputTokens: count, text: count, reasoningTokens: count });
  fc.assert(fc.property(fc.array(model, { minLength: 1, maxLength: 12 }), (models) => {
    const state = createReducerState();
    const usage = models.map(({ inputTokens, text, reasoningTokens }) => ({
      inputTokens, outputTokens: text + reasoningTokens, reasoningTokens,
    }));
    applyAguiEvent(state, { type: 'RUN_FINISHED', usage });
    expect(state.usage.reasoningTokens).toBe(models.reduce((n, m) => n + m.reasoningTokens, 0));
    expect(state.usage.totalTokens).toBe(models.reduce((n, m) => n + m.inputTokens + m.text + m.reasoningTokens, 0));
    const legacy = createReducerState();
    for (const entry of usage) accumulateUsage(legacy, entry);
    expect(state.usage).toEqual(legacy.usage);
  }), { numRuns: 100, seed: 42 });
});
