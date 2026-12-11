// A renderer and its agent-facing contract live together in the web client.
export function activate(api) {
  return api.registerComponent('StockTicker', renderTicker, {
    category: 'data',
    description: 'Display a stock quote supplied by the user or a data source.',
    keywords: ['stock', 'ticker', 'quote', 'price'],
    props: {
      symbol: { type: 'string', description: 'Market symbol' },
      price: { type: 'number', description: 'Price in USD' },
      deltaPct: { type: 'number', description: 'Daily percentage change in percentage points' },
    },
    required: ['symbol', 'price'],
    notes: 'Use numeric values. The renderer applies currency and percentage formatting.',
    example: { id: 'tick', component: 'StockTicker', symbol: 'NVDA', price: 142.5, deltaPct: 1.2 },
  });
}

function renderTicker(element, component, context) {
  const dollars = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' });
  const percent = new Intl.NumberFormat('en-US', { signDisplay: 'exceptZero', maximumFractionDigits: 2 });
  function update(_component, { resolvedProps }) {
    const { symbol, price, deltaPct } = resolvedProps;
    const change = Number.isFinite(deltaPct) ? ` (${percent.format(deltaPct)}%)` : '';
    element.textContent = `${symbol}  ${Number.isFinite(price) ? dollars.format(price) : '—'}${change}`;
  }
  update(component, context);
  return { update };
}
