import { expect, it } from 'vitest';
import { modelSearchKey } from './format';

it('matches the same model across subscription labels and API IDs', () => {
  const query = modelSearchKey('GPT-6.3 Astra');
  for (const name of ['GPT-6.3-Astra (ChatGPT)', 'openai:gpt-6.3-astra', 'GPT‑6.3 Astra']) {
    expect(modelSearchKey(name)).toContain(query);
  }
  expect(modelSearchKey('GPT-6.2-Astra')).not.toContain(query);
});
