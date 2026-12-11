// These suggestions only appear in the disposable demo workspace.
export function activate(api) {
  const dispose = [
    'Show a donut chart',
    'Show a stock ticker',
    'Open Workbench',
    'List components',
  ].map((prompt) => api.registerStarterPrompt(prompt));
  return () => dispose.forEach((remove) => remove());
}
