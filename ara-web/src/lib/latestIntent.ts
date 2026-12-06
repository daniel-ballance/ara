/**
 * Coalesces user intents issued while a lazy chunk is loading: only the latest one runs, once, after
 * the load settles, and only if `guard` still accepts it (e.g. a keyboard open only while the trigger
 * still has focus). Two rapid clicks therefore never queue an open-then-close pair.
 */
export class LatestIntent<T> {
  private latest: { intent: T } | null = null;

  constructor(
    private readonly load: () => Promise<unknown>,
    private readonly run: (intent: T) => void,
    private readonly guard: (intent: T) => boolean = () => true,
  ) {}

  /** A load is in flight and holding an intent. */
  get waiting(): boolean {
    return this.latest !== null;
  }

  request(intent: T): void {
    const idle = this.latest === null;
    this.latest = { intent };
    if (!idle) return;
    this.load().then(
      () => {
        const pending = this.latest;
        this.latest = null;
        if (pending && this.guard(pending.intent)) this.run(pending.intent);
      },
      () => {
        this.latest = null;
      },
    );
  }
}
