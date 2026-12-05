import { describe, expect, it } from 'vitest';
import { renderMarkdownToHtml, stripChatGPTPuaMarkup } from './markdown';

describe('markdown ChatGPT PUA citation sanitization', () => {
  it('strips ChatGPT PUA cite/filecite markers and preserves entity display names', () => {
    const raw =
      'He led by **2,284,967 votes**. \ue200cite\ue202turn683969view2\ue202turn625332view0\ue201\n' +
      'In \ue200entity\ue202["location","Pennsylvania","US"]\ue201, ' +
      '\ue203Electoral College\ue204 votes decided it.';
    expect(stripChatGPTPuaMarkup(raw)).toBe(
      'He led by **2,284,967 votes**. \nIn Pennsylvania, Electoral College votes decided it.',
    );

    const html = renderMarkdownToHtml(raw);
    expect(html).not.toContain('cite');
    expect(html).not.toContain('turn683969view2');
    expect(html).not.toMatch(/[\ue200-\ue206]/);
    expect(html).toContain('Pennsylvania');
    expect(html).toContain('Electoral College');
  });

  it('drops unclosed PUA tags at line boundaries without eating subsequent text', () => {
    expect(stripChatGPTPuaMarkup('First \ue200cite\ue202turn0\nSecond')).toBe('First \nSecond');
  });
});
