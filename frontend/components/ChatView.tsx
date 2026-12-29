"use client";

import {
  type FormEvent,
  type KeyboardEvent,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";

import {
  createConversation,
  describeStartError,
  endConversation,
  sendMessage,
} from "@/lib/api";

const MAX_CHARS = 2000;
/** Connecting for longer than this means the API is waking up: tell the visitor. */
const SLOW_START_MS = 4000;

export type Role = "user" | "assistant";

export interface TranscriptLine {
  role: Role;
  content: string;
}

interface ChatMessage {
  id: number;
  role: Role;
  content: string;
}

type Phase = "connecting" | "ready" | "replying" | "ended" | "failed";

export interface ChatViewProps {
  /** Called whenever the conversation ends, by the agent or the visitor. */
  onEnded?: () => void;
  /** Increment to end the current conversation (e.g. the header's "End chat" button). */
  endSignal: number;
  onActiveChange?: (active: boolean) => void;
  /** Called once the visitor sends their first message. */
  onVisitorSpoke?: () => void;
  /** Continue an existing conversation (e.g. a dropped voice call) instead of starting one. */
  resume?: { conversationId: string; lines: TranscriptLine[] };
}

export function ChatView({
  onEnded,
  endSignal,
  onActiveChange,
  onVisitorSpoke,
  resume,
}: ChatViewProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [phase, setPhase] = useState<Phase>("connecting");
  const [notice, setNotice] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [slowStart, setSlowStart] = useState(false);
  const conversationId = useRef<string | null>(null);
  const visitorSpoke = useRef(false);
  const nextId = useRef(0);
  const scroller = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);

  const add = useCallback((role: Role, content: string) => {
    const id = nextId.current++;
    setMessages((current) => [...current, { id, role, content }]);
    return id;
  }, []);

  const appendTo = useCallback((id: number, text: string) => {
    setMessages((current) =>
      current.map((m) =>
        m.id === id ? { ...m, content: m.content + text } : m,
      ),
    );
  }, []);

  const start = useCallback(async () => {
    setPhase("connecting");
    setNotice(null);
    setMessages([]);
    conversationId.current = null;
    visitorSpoke.current = false;
    try {
      const conversation = await createConversation("text");
      conversationId.current = conversation.conversationId;
      add("assistant", conversation.greeting);
      setPhase("ready");
    } catch (error) {
      setPhase("failed");
      setNotice(describeStartError(error));
    }
  }, [add]);

  // Start (or resume) once on mount. The ref stops React's dev-mode double effect from
  // creating two conversations. Later restarts come from the "Start a new conversation" button.
  const started = useRef(false);
  useEffect(() => {
    if (started.current) {
      return;
    }
    started.current = true;
    if (resume) {
      conversationId.current = resume.conversationId;
      visitorSpoke.current = resume.lines.some((line) => line.role === "user");
      resume.lines.forEach((line) => add(line.role, line.content));
      setPhase("ready");
    } else {
      void start();
    }
  }, [add, resume, start]);

  // Unmounting before the visitor said anything (e.g. switching to voice) closes the empty
  // conversation; the backend marks it done without running the pipeline.
  const phaseRef = useRef(phase);
  phaseRef.current = phase;
  useEffect(
    () => () => {
      const id = conversationId.current;
      if (id && !visitorSpoke.current && phaseRef.current !== "ended") {
        endConversation(id);
      }
    },
    [],
  );

  const finish = useCallback(
    (byVisitor: boolean) => {
      if (byVisitor && conversationId.current && phase !== "ended") {
        endConversation(conversationId.current);
      }
      setPhase("ended");
      onEnded?.();
    },
    [onEnded, phase],
  );

  // The header's "End chat" button.
  const lastEndSignal = useRef(endSignal);
  useEffect(() => {
    if (endSignal !== lastEndSignal.current) {
      lastEndSignal.current = endSignal;
      finish(true);
    }
  }, [endSignal, finish]);

  // Leaving the page counts as the visitor closing the widget (SPEC section 11, /end).
  useEffect(() => {
    const onPageHide = () => {
      if (conversationId.current && visitorSpoke.current && phase !== "ended") {
        endConversation(conversationId.current);
      }
    };
    window.addEventListener("pagehide", onPageHide);
    return () => window.removeEventListener("pagehide", onPageHide);
  }, [phase]);

  useEffect(() => {
    if (phase !== "connecting") {
      return;
    }
    const timer = setTimeout(() => setSlowStart(true), SLOW_START_MS);
    return () => {
      clearTimeout(timer);
      setSlowStart(false);
    };
  }, [phase]);

  useEffect(() => {
    onActiveChange?.(phase === "ready" || phase === "replying");
  }, [phase, onActiveChange]);

  useEffect(() => {
    scroller.current?.scrollTo({
      top: scroller.current.scrollHeight,
      behavior: "smooth",
    });
  }, [messages, notice]);

  useEffect(() => {
    if (phase === "ready") {
      input.current?.focus();
    }
  }, [phase]);

  const send = useCallback(async () => {
    const content = draft.trim();
    const id = conversationId.current;
    if (!content || !id || phase !== "ready") {
      return;
    }
    setDraft("");
    setNotice(null);
    add("user", content);
    if (!visitorSpoke.current) {
      visitorSpoke.current = true;
      onVisitorSpoke?.();
    }
    setPhase("replying");
    const replyId = add("assistant", "");
    let ended = false;
    try {
      await sendMessage(id, content, (event) => {
        if (event.type === "token") {
          appendTo(replyId, event.text);
        } else if (event.type === "error") {
          setNotice(event.message);
        } else {
          ended = event.ended;
        }
      });
    } catch {
      setNotice("Something went wrong sending that. Please try again.");
    }
    // Drop the placeholder bubble if nothing arrived.
    setMessages((current) =>
      current.filter((m) => m.id !== replyId || m.content !== ""),
    );
    if (ended) {
      finish(false);
    } else {
      setPhase("ready");
    }
  }, [add, appendTo, draft, finish, onVisitorSpoke, phase]);

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    void send();
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (
      event.key === "Enter" &&
      !event.shiftKey &&
      !event.nativeEvent.isComposing
    ) {
      event.preventDefault();
      void send();
    }
  };

  // Grow the textarea with its content, up to a few lines.
  useEffect(() => {
    const el = input.current;
    if (el) {
      el.style.height = "auto";
      el.style.height = `${Math.min(el.scrollHeight, 128)}px`;
      // Only show a scrollbar once the text outgrows the maximum height.
      el.style.overflowY = el.scrollHeight > 128 ? "auto" : "hidden";
    }
  }, [draft]);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div
        ref={scroller}
        className="flex-1 space-y-3 overflow-y-auto overscroll-contain px-4 py-4"
        role="log"
        aria-live="polite"
        aria-label="Conversation"
      >
        {phase === "connecting" && <TypingDots label="Connecting" />}
        {phase === "connecting" && slowStart && (
          <p className="text-sm text-neutral-500 dark:text-neutral-400">
            Waking the assistant up. This can take up to a minute.
          </p>
        )}
        {messages.map((m) =>
          m.role === "assistant" && m.content === "" ? (
            <TypingDots key={m.id} label="Assistant is typing" />
          ) : (
            <Bubble key={m.id} role={m.role} content={m.content} />
          ),
        )}
        {notice && (
          <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950/60 dark:text-amber-200">
            {notice}
          </p>
        )}
      </div>

      {phase === "ended" || phase === "failed" ? (
        <div className="border-t border-neutral-200 px-4 py-4 text-center dark:border-neutral-800">
          {phase === "ended" && (
            <p className="mb-3 text-sm text-neutral-600 dark:text-neutral-400">
              Conversation ended. Thanks for sharing your project.
            </p>
          )}
          <button
            type="button"
            onClick={() => void start()}
            className="rounded-full bg-neutral-900 px-4 py-2 text-sm font-medium text-white hover:bg-neutral-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-neutral-900 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
          >
            {phase === "ended" ? "Start a new conversation" : "Try again"}
          </button>
        </div>
      ) : (
        <form
          onSubmit={onSubmit}
          className="flex items-end gap-2 border-t border-neutral-200 px-3 py-3 dark:border-neutral-800"
        >
          <label htmlFor="agent-input" className="sr-only">
            Your message
          </label>
          <textarea
            id="agent-input"
            ref={input}
            rows={1}
            value={draft}
            maxLength={MAX_CHARS}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={onKeyDown}
            disabled={phase !== "ready"}
            placeholder={
              phase === "replying"
                ? "Assistant is replying…"
                : "Type your message…"
            }
            // 16px text keeps iOS Safari from zooming in on focus.
            className="max-h-32 min-h-10 flex-1 resize-none rounded-2xl border border-neutral-300 bg-white px-4 py-2 text-base text-neutral-900 placeholder:text-neutral-400 focus:border-neutral-500 focus:outline-none disabled:opacity-60 dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-100"
          />
          <button
            type="submit"
            disabled={phase !== "ready" || draft.trim() === ""}
            aria-label="Send message"
            className="flex size-10 shrink-0 items-center justify-center rounded-full bg-neutral-900 text-white transition hover:bg-neutral-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-neutral-900 disabled:opacity-40 dark:bg-white dark:text-neutral-900"
          >
            <svg
              viewBox="0 0 20 20"
              fill="currentColor"
              className="size-5"
              aria-hidden="true"
            >
              <path d="M3.1 2.3a.75.75 0 0 1 .8-.1l13.5 7.1a.75.75 0 0 1 0 1.4L3.9 17.8a.75.75 0 0 1-1-.9L4.6 11H10a.75.75 0 0 0 0-1.5H4.6L2.9 3.1a.75.75 0 0 1 .2-.8Z" />
            </svg>
          </button>
        </form>
      )}
    </div>
  );
}

function Bubble({ role, content }: { role: Role; content: string }) {
  const mine = role === "user";
  return (
    <div className={`flex ${mine ? "justify-end" : "justify-start"}`}>
      <p
        className={`max-w-[85%] whitespace-pre-wrap break-words rounded-2xl px-4 py-2 text-[15px] leading-relaxed ${
          mine
            ? "rounded-br-md bg-neutral-900 text-white dark:bg-white dark:text-neutral-900"
            : "rounded-bl-md bg-neutral-100 text-neutral-900 dark:bg-neutral-800 dark:text-neutral-100"
        }`}
      >
        <span className="sr-only">{mine ? "You: " : "Assistant: "}</span>
        {content}
      </p>
    </div>
  );
}

function TypingDots({ label }: { label: string }) {
  return (
    <div className="flex justify-start" role="status" aria-label={label}>
      <div className="flex gap-1 rounded-2xl rounded-bl-md bg-neutral-100 px-4 py-3 dark:bg-neutral-800">
        {[0, 150, 300].map((delay) => (
          <span
            key={delay}
            className="size-2 animate-bounce rounded-full bg-neutral-400"
            style={{ animationDelay: `${delay}ms` }}
          />
        ))}
      </div>
    </div>
  );
}
