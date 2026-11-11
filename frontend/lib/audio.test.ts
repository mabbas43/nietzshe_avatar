import { describe, expect, it } from "vitest";

import { downsample, floatToPcm16, level, pcm16ToFloat } from "./audio";

describe("downsample", () => {
  it("is a no-op at the same rate", () => {
    const input = new Float32Array([0.1, 0.2]);
    expect(downsample(input, 16000, 16000)).toBe(input);
  });

  it("produces the expected length and interpolates", () => {
    const input = new Float32Array(480).map((_, i) => i / 480);
    const output = downsample(input, 48000, 16000);
    expect(output.length).toBe(160);
    expect(output[1]).toBeCloseTo(3 / 480);
  });
});

describe("PCM16 conversion", () => {
  it("clamps and scales floats", () => {
    expect(
      Array.from(floatToPcm16(new Float32Array([0, 1, -1, 2, -2]))),
    ).toEqual([0, 32767, -32768, 32767, -32768]);
  });

  it("round-trips within quantisation error", () => {
    const input = new Float32Array([0.5, -0.25, 0.001]);
    const back = pcm16ToFloat(floatToPcm16(input).buffer as ArrayBuffer);
    back.forEach((value, i) => expect(value).toBeCloseTo(input[i], 3));
  });

  it("ignores a trailing odd byte", () => {
    expect(pcm16ToFloat(new ArrayBuffer(5)).length).toBe(2);
  });
});

describe("level", () => {
  it("is 0 for silence and ~0.707 for a full-scale sine", () => {
    expect(level(new Float32Array(100))).toBe(0);
    const sine = new Float32Array(1000).map((_, i) =>
      Math.sin((2 * Math.PI * i) / 100),
    );
    expect(level(sine)).toBeCloseTo(Math.SQRT1_2, 2);
  });
});
