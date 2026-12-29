/**
 * The API runs on a free host that sleeps when idle and takes about a minute to wake. The page
 * calls `wake()` on load, so much of that wait happens while the visitor is still reading.
 */
export interface WakerOptions {
  /** One health check: true if the API answered. */
  check: () => Promise<boolean>;
  sleep?: (ms: number) => Promise<void>;
  now?: () => number;
  /** Give up after this long. */
  timeoutMs?: number;
  /** Pause between failed checks. */
  retryMs?: number;
  /** Trust an earlier success for this long; must be under the host's idle limit (15 min). */
  freshMs?: number;
}

/** Returns `wake`, which resolves to whether the API is up. Concurrent calls share one wait. */
export function createWaker({
  check,
  sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  now = Date.now,
  timeoutMs = 120_000,
  retryMs = 2_000,
  freshMs = 10 * 60_000,
}: WakerOptions): () => Promise<boolean> {
  let awakeAt: number | null = null;
  let pending: Promise<boolean> | null = null;

  async function poll(): Promise<boolean> {
    const deadline = now() + timeoutMs;
    for (;;) {
      if (await check().catch(() => false)) {
        awakeAt = now();
        return true;
      }
      if (now() + retryMs >= deadline) {
        return false;
      }
      await sleep(retryMs);
    }
  }

  return () => {
    if (awakeAt !== null && now() - awakeAt < freshMs) {
      return Promise.resolve(true);
    }
    pending ??= poll().finally(() => {
      pending = null;
    });
    return pending;
  };
}
