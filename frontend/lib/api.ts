/** Typed client for the intake agent API (SPEC section 11). */
import { type AgentEvent, SSEParser } from "./sse";
import { createWaker } from "./wake";

export const API_URL = (
  process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000"
).replace(/\/$/, "");

/** Voice needs STT/TTS keys and an always-on API, so it is off unless enabled at build time. */
export const VOICE_ENABLED = process.env.NEXT_PUBLIC_VOICE_ENABLED === "true";

/** Wakes the API if its host put it to sleep; resolves to whether it is up. */
export const wakeApi = createWaker({
  check: async () => {
    const response = await fetch(`${API_URL}/api/health`, {
      cache: "no-store",
      signal: AbortSignal.timeout(90_000),
    });
    return response.ok;
  },
});

export type Channel = "text" | "voice";

export interface Conversation {
  conversationId: string;
  greeting: string;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function errorFrom(response: Response): Promise<ApiError> {
  let detail = response.statusText;
  try {
    const body: unknown = await response.json();
    if (typeof body === "object" && body !== null && "detail" in body) {
      detail = String((body as { detail: unknown }).detail);
    }
  } catch {
    // Body wasn't JSON; keep the status text.
  }
  return new ApiError(detail, response.status);
}

/** What to tell the visitor when a conversation can't be started. */
export function describeStartError(error: unknown): string {
  // 429 carries a friendly message from the server (the hourly conversation limit).
  if (error instanceof ApiError && error.status === 429) {
    return error.message;
  }
  return "Couldn't reach the assistant. Check your connection and try again.";
}

export async function createConversation(
  channel: Channel = "text",
): Promise<Conversation> {
  if (!(await wakeApi())) {
    throw new Error("API did not wake up");
  }
  const response = await fetch(`${API_URL}/api/conversations`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ channel }),
  });
  if (!response.ok) {
    throw await errorFrom(response);
  }
  const body = (await response.json()) as {
    conversation_id: string;
    greeting: string;
  };
  return { conversationId: body.conversation_id, greeting: body.greeting };
}

/** Send a visitor message; calls `onEvent` for each streamed event until the turn is done. */
export async function sendMessage(
  conversationId: string,
  content: string,
  onEvent: (event: AgentEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(
    `${API_URL}/api/conversations/${conversationId}/messages`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "text/event-stream",
      },
      body: JSON.stringify({ content }),
      signal,
    },
  );
  if (!response.ok || !response.body) {
    throw await errorFrom(response);
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  const parser = new SSEParser();
  for (;;) {
    const { value, done } = await reader.read();
    if (done) {
      break;
    }
    for (const event of parser.feed(value)) {
      onEvent(event);
    }
  }
}

/** Tell the backend the visitor left. `keepalive` lets it finish while the page unloads. */
export function endConversation(conversationId: string): void {
  void fetch(`${API_URL}/api/conversations/${conversationId}/end`, {
    method: "POST",
    keepalive: true,
  }).catch(() => undefined);
}

/** WebSocket URL for a voice call (SPEC section 11). */
export function voiceSocketUrl(conversationId: string): string {
  return `${API_URL.replace(/^http/, "ws")}/ws/voice/${conversationId}`;
}
