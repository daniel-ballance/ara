function keepCaretVisible(el: HTMLTextAreaElement) {
  if (el.scrollHeight <= el.clientHeight + 1) return;
  const pos = el.selectionEnd ?? el.value.length;
  if (pos >= el.value.length) {
    el.scrollTop = el.scrollHeight;
    return;
  }
  // Measure exact wrapped caret vertical offset for mid-draft edits.
  const cs = getComputedStyle(el);
  const mirror = document.createElement('div');
  mirror.style.position = 'fixed';
  mirror.style.visibility = 'hidden';
  mirror.style.pointerEvents = 'none';
  mirror.style.top = '0';
  mirror.style.left = '-9999px';
  mirror.style.boxSizing = 'border-box';
  mirror.style.width = `${el.clientWidth}px`;
  mirror.style.font = cs.font;
  mirror.style.letterSpacing = cs.letterSpacing;
  mirror.style.lineHeight = cs.lineHeight;
  mirror.style.padding = cs.padding;
  mirror.style.whiteSpace = 'pre-wrap';
  mirror.style.overflowWrap = 'break-word';
  mirror.style.wordBreak = cs.wordBreak;
  mirror.textContent = el.value.slice(0, pos);
  const marker = document.createElement('span');
  marker.textContent = '\u200b';
  mirror.appendChild(marker);
  document.body.appendChild(mirror);
  const caretTop = marker.offsetTop;
  const lineHeight = parseFloat(cs.lineHeight) || marker.offsetHeight || 20;
  mirror.remove();

  const paddingBottom = parseFloat(cs.paddingBottom) || 0;
  if (caretTop < el.scrollTop) {
    el.scrollTop = Math.max(0, caretTop);
  } else if (caretTop + lineHeight + paddingBottom > el.scrollTop + el.clientHeight) {
    el.scrollTop = Math.max(0, caretTop + lineHeight + paddingBottom - el.clientHeight);
  }
}

export function createComposerCaret(getTextarea: () => HTMLTextAreaElement | undefined) {
  let caretRaf: number | null = null;
  let caretRaf2: number | null = null;

  function schedule() {
    if (typeof requestAnimationFrame === 'undefined') return;
    if (caretRaf !== null) cancelAnimationFrame(caretRaf);
    if (caretRaf2 !== null) cancelAnimationFrame(caretRaf2);
    // Run across two animation frames: iOS Safari with `field-sizing: content`
    // can defer updating scrollHeight past the first frame after an input event.
    caretRaf = requestAnimationFrame(() => {
      caretRaf = null;
      const textarea = getTextarea();
      if (textarea) keepCaretVisible(textarea);
      caretRaf2 = requestAnimationFrame(() => {
        caretRaf2 = null;
        const textarea = getTextarea();
        if (textarea) keepCaretVisible(textarea);
      });
    });
  }

  function cancel() {
    if (caretRaf !== null) cancelAnimationFrame(caretRaf);
    if (caretRaf2 !== null) cancelAnimationFrame(caretRaf2);
  }

  return { schedule, cancel };
}
