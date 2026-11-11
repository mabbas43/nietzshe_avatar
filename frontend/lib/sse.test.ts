import { describe, expect, it } from "vitest";

import { SSEParser } from "./sse";

describe("SSEParser", () => {
  it("parses complete events", () => {
    const parser = new SSEParser();
    const events = parser.feed(
      'data: {"type":"token","text":"Hi."}\n\ndata: {"type":"done","ended":false}\n\n',
    );
    expect(events).toEqual([
      { type: "token", text: "Hi." },
      { type: "done", ended: false },
    ]);
  });

  it("buffers events split across chunks", () => {
    const parser = new SSEParser();
    expect(parser.feed('data: {"type":"tok')).toEqual([]);
    expect(parser.feed('en","text":" there"}\n')).toEqual([]);
    expect(parser.feed("\n")).toEqual([{ type: "token", text: " there" }]);
  });

  it("handles CRLF line endings", () => {
    const parser = new SSEParser();
    expect(parser.feed('data: {"type":"done","ended":true}\r\n\r\n')).toEqual([
      { type: "done", ended: true },
    ]);
  });

  it("skips malformed and unknown events", () => {
    const parser = new SSEParser();
    const events = parser.feed(
      'data: not json\n\ndata: {"type":"mystery"}\n\ndata: {"type":"error","message":"x"}\n\n',
    );
    expect(events).toEqual([{ type: "error", message: "x" }]);
  });
});
