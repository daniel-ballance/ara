import type { UsageTotals } from '../types';

export function accumulateUsage(state: { usage: UsageTotals }, raw: unknown): void {
  // AG-UI 1.0 reports one entry per provider/model. Older clients send one object.
  for (const entry of Array.isArray(raw) ? raw : [raw]) {
    if (!Array.isArray(entry)) accumulateModelUsage(state, entry);
  }
}

function accumulateModelUsage(state: { usage: UsageTotals }, raw: unknown): void {
  if (!raw || typeof raw !== 'object') return;
  const u = raw as Record<string, unknown>;
  const tokens = (value: unknown): number => {
    const count = typeof value === 'number' || typeof value === 'string' ? Number(value) : 0;
    return Number.isSafeInteger(count) && count >= 0 ? count : 0;
  };
  const add = (a: number, b: number) => Math.min(Number.MAX_SAFE_INTEGER, a + b);
  const inTok = tokens(u.inputTokens ?? u.input_tokens);
  const outTok = tokens(u.outputTokens ?? u.output_tokens);
  const totTok = tokens(u.totalTokens ?? u.total_tokens ?? add(inTok, outTok));
  const reasonTok = tokens(u.reasoningTokens ?? u.reasoning_tokens);
  const cacheTok = tokens(u.cachedInputTokens ?? u.cached_input_tokens);
  state.usage = {
    inputTokens: add(state.usage.inputTokens, inTok),
    outputTokens: add(state.usage.outputTokens, outTok),
    totalTokens: add(state.usage.totalTokens, totTok),
    reasoningTokens: add(state.usage.reasoningTokens, reasonTok),
    cachedInputTokens: add(state.usage.cachedInputTokens, cacheTok),
    lastInputTokens: inTok > 0 ? inTok : state.usage.lastInputTokens,
  };
}
