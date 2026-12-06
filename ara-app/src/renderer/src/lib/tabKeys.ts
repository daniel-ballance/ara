export function navigateTabs(event: KeyboardEvent, select: (index: number) => void): void {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
  const tabs = Array.from((event.currentTarget as HTMLElement).querySelectorAll<HTMLButtonElement>('[role="tab"]'));
  const current = tabs.indexOf(event.target as HTMLButtonElement);
  if (current < 0) return;
  event.preventDefault();
  const rtl = getComputedStyle(tabs[current]).direction === 'rtl';
  const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1
    : (current + tabs.length + ((event.key === 'ArrowRight') !== rtl ? 1 : -1)) % tabs.length;
  select(next);
  tabs[next]?.focus();
}
