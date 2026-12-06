import { editCallDidNotApply, extractDiffDetail, extractStructuredDiffs, type ExtractedDiff } from './editDiff';
import { describeToolIntent, type ToolIntent } from './toolIntent';
import type { TranscriptItem } from './types';

export type ToolStep = Extract<TranscriptItem, { kind: 'tool' }>;
type AnalysisInputs = Pick<ToolStep, 'name' | 'argsRaw' | 'result' | 'status'>;

interface ToolStepAnalysis {
  intent: ToolIntent;
  diff: ExtractedDiff | null;
  diffs: Array<{ diff: ExtractedDiff; detail: string | undefined }>;
  didNotApply: boolean;
}

const completed = new WeakMap<ToolStep, { inputs: AnalysisInputs; analysis: ToolStepAnalysis }>();

export function analyzeToolStep(step: ToolStep): ToolStepAnalysis {
  const { name, argsRaw, result, status } = step;
  const cached = completed.get(step);
  if (cached && cached.inputs.name === name && cached.inputs.argsRaw === argsRaw &&
      cached.inputs.result === result && cached.inputs.status === status) {
    return cached.analysis;
  }

  const intent = describeToolIntent(name, argsRaw);
  const didNotApply = editCallDidNotApply(result);
  const diffs = status === 'error' || didNotApply ? [] :
    extractStructuredDiffs(name, argsRaw, result, status, intent);
  const analysis = {
    intent,
    diff: diffs.length === 1 ? diffs[0] : null,
    diffs: diffs.map((diff) => ({ diff, detail: extractDiffDetail(diff) })),
    didNotApply,
  };

  if (status === 'running') completed.delete(step);
  else completed.set(step, { inputs: { name, argsRaw, result, status }, analysis });
  return analysis;
}
