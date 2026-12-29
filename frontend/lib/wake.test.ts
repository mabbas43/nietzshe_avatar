import { describe, expect, it } from "vitest";

import { createWaker } from "./wake";

function setup(results: (boolean | Error)[], timeoutMs = 60_000) {
  let time = 0;
  let checks = 0;
  const wake = createWaker({
    check: async () => {
      const result = results[Math.min(checks++, results.length - 1)];
      if (result instanceof Error) {
        throw result;
      }
      return result;
    },
    sleep: async (ms) => {
      time += ms;
    },
    now: () => time,
    timeoutMs,
  });
  return {
    wake,
    checks: () => checks,
    advance: (ms: number) => {
      time += ms;
    },
  };
}

describe("createWaker", () => {
  it("retries failed and rejected checks until the API answers", async () => {
    const { wake, checks } = setup([new Error("network"), false, true]);
    expect(await wake()).toBe(true);
    expect(checks()).toBe(3);
  });

  it("gives up after the timeout", async () => {
    const { wake, checks } = setup([false], 10_000);
    expect(await wake()).toBe(false);
    expect(checks()).toBe(5);
  });

  it("shares one wait between concurrent callers", async () => {
    const { wake, checks } = setup([false, true]);
    expect(await Promise.all([wake(), wake()])).toEqual([true, true]);
    expect(checks()).toBe(2);
  });

  it("checks again only once the last success is stale", async () => {
    const { wake, checks, advance } = setup([true]);
    await wake();
    await wake();
    expect(checks()).toBe(1);
    advance(11 * 60_000);
    await wake();
    expect(checks()).toBe(2);
  });
});
