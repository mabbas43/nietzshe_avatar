/** Server-sent events from the conversation API (SPEC section 11). */
export type AgentEvent =
  | { type: "token"; text: string }
  | { type: "error"; message: string }
  | { type: "done"; ended: boolean };

function isAgentEvent(value: unknown): value is AgentEvent {
  if (typeof value !== "object" || value === null || !("type" in value)) {
    return false;
  }
  const event = value as Record<string, unknown>;
  switch (event.type) {
    case "token":
      return typeof event.text === "string";
    case "error":
      return typeof event.message === "string";
    case "done":
      return typeof event.ended === "boolean";
    default:
      return false;
  }
}

/**
 * Incremental SSE parser: feed decoded text chunks as they arrive, get back complete events.
 * Chunks can split an event anywhere, so incomplete data stays buffered until the blank line.
 */
export class SSEParser {
  private buffer = "";

  feed(chunk: string): AgentEvent[] {
    this.buffer += chunk.replace(/\r\n/g, "\n");
    const events: AgentEvent[] = [];
    let boundary = this.buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const block = this.buffer.slice(0, boundary);
      this.buffer = this.buffer.slice(boundary + 2);
      const data = block
        .split("\n")
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).replace(/^ /, ""))
        .join("\n");
      if (data) {
        try {
          const parsed: unknown = JSON.parse(data);
          if (isAgentEvent(parsed)) {
            events.push(parsed);
          }
        } catch {
          // Not JSON: ignore the event rather than breaking the stream.
        }
      }
      boundary = this.buffer.indexOf("\n\n");
    }
    return events;
  }
}
