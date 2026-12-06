import { createHighlighter } from '@ara/ui/visualizers/highlight';
import { recordRender, renderStart } from './client-perf';

export const { loadHighlighter, highlightCodeElement } = createHighlighter((highlight) => (code, lang) => {
  const start = renderStart();
  try {
    return highlight(code, lang);
  } finally {
    recordRender('highlight', start);
  }
});
