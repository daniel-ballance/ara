import { createHighlighter } from '@ara/ui/visualizers/highlight';
import { recordRender, renderStart } from './client-perf';

export const { loadHighlighter, highlightCodeElement } = createHighlighter((render) => {
  const start = renderStart();
  try {
    return render();
  } finally {
    recordRender('highlight', start);
  }
});
