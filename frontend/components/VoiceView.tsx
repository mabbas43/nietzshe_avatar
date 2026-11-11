"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { createConversation, endConversation, voiceSocketUrl } from "@/lib/api";
import { MicCapture, MicError, PcmPlayer } from "@/lib/audio";

import type { TranscriptLine } from "./ChatView";

type Phase =
  "idle" | "connecting" | "live" | "ending" | "ended" | "dropped" | "failed";

type ServerMessage =
  | {
      type: "transcript";
      role: "user" | "assistant";
      text: string;
      final: boolean;
    }
  | { type: "interrupt" }
  | { type: "ended" }
  | { type: "error"; message: string };

function parseServerMessage(raw: string): ServerMessage | null {
  try {
    const value: unknown = JSON.parse(raw);
    if (typeof value === "object" && value !== null && "type" in value) {
      return value as ServerMessage;
    }
  } catch {
    // Ignore anything that isn't JSON.
  }
  return null;
}

export interface VoiceViewProps {
  /** A dropped call can carry on in text: same conversation, transcript so far. */
  onContinueInText: (conversationId: string, lines: TranscriptLine[]) => void;
  onActiveChange?: (active: boolean) => void;
  /** Increment to hang up (the header's "End chat" button). */
  endSignal: number;
  onUseText: () => void;
}

export function VoiceView({
  onContinueInText,
  onActiveChange,
  endSignal,
  onUseText,
}: VoiceViewProps) {
  const [phase, setPhase] = useState<Phase>("idle");
  const [lines, setLines] = useState<TranscriptLine[]>([]);
  const [partial, setPartial] = useState("");
  const [micLevel, setMicLevel] = useState(0);
  const [notice, setNotice] = useState<string | null>(null);
  const socket = useRef<WebSocket | null>(null);
  const mic = useRef<MicCapture | null>(null);
  const player = useRef<PcmPlayer | null>(null);
  const conversationId = useRef<string | null>(null);
  const phaseRef = useRef<Phase>("idle");
  const linesRef = useRef<TranscriptLine[]>([]);
  const scroller = useRef<HTMLDivElement>(null);

  const setPhaseBoth = useCallback((next: Phase) => {
    phaseRef.current = next;
    setPhase(next);
  }, []);

  const addLine = useCallback((line: TranscriptLine) => {
    linesRef.current = [...linesRef.current, line];
    setLines(linesRef.current);
  }, []);

  const teardown = useCallback(() => {
    mic.current?.stop();
    mic.current = null;
    player.current?.close();
    player.current = null;
    const ws = socket.current;
    socket.current = null;
    if (ws && ws.readyState <= WebSocket.OPEN) {
      ws.close();
    }
    setMicLevel(0);
    setPartial("");
  }, []);

  useEffect(() => teardown, [teardown]);

  useEffect(() => {
    onActiveChange?.(phase === "live" || phase === "connecting");
  }, [phase, onActiveChange]);

  useEffect(() => {
    scroller.current?.scrollTo({
      top: scroller.current.scrollHeight,
      behavior: "smooth",
    });
  }, [lines, partial]);

  const onServerMessage = useCallback(
    (message: ServerMessage) => {
      switch (message.type) {
        case "transcript":
          if (message.role === "user" && !message.final) {
            setPartial(message.text);
          } else {
            if (message.role === "user") {
              setPartial("");
            }
            addLine({ role: message.role, content: message.text });
          }
          break;
        case "interrupt":
          player.current?.clear();
          break;
        case "ended":
          setPhaseBoth("ended");
          teardown();
          break;
        case "error":
          setNotice(message.message);
          // Refused before the call got going (e.g. voice not configured): that's a failure
          // to start, not a dropped call, so don't offer "continue in text".
          if (linesRef.current.length === 0) {
            if (conversationId.current) {
              endConversation(conversationId.current); // empty, so it's closed as done
            }
            setPhaseBoth("failed");
            teardown();
          }
          break;
      }
    },
    [addLine, setPhaseBoth, teardown],
  );

  const start = useCallback(async () => {
    setNotice(null);
    setLines([]);
    linesRef.current = [];
    setPhaseBoth("connecting");
    // Created inside the click handler so the browser lets it play audio.
    player.current = new PcmPlayer();
    await player.current.resume();

    // Mic first: if the visitor blocks it, no conversation gets created.
    const capture = new MicCapture();
    mic.current = capture;
    let ws: WebSocket | null = null;
    try {
      await capture.start(
        (pcm) => {
          if (ws?.readyState === WebSocket.OPEN) {
            ws.send(pcm);
          }
        },
        (value) => setMicLevel(value),
      );
    } catch (error) {
      setPhaseBoth("failed");
      setNotice(
        error instanceof MicError
          ? "Microphone access was blocked. Allow it in your browser, or use text chat."
          : "Couldn't start the microphone.",
      );
      teardown();
      return;
    }

    try {
      const conversation = await createConversation("voice");
      conversationId.current = conversation.conversationId;
    } catch {
      setPhaseBoth("failed");
      setNotice(
        "Couldn't reach the assistant. Check your connection and try again.",
      );
      teardown();
      return;
    }

    ws = new WebSocket(voiceSocketUrl(conversationId.current));
    ws.binaryType = "arraybuffer";
    socket.current = ws;

    ws.onopen = () => setPhaseBoth("live");
    ws.onmessage = (event: MessageEvent<ArrayBuffer | string>) => {
      if (typeof event.data === "string") {
        const message = parseServerMessage(event.data);
        if (message) {
          onServerMessage(message);
        }
      } else {
        player.current?.enqueue(event.data);
      }
    };
    ws.onclose = () => {
      if (phaseRef.current === "live" || phaseRef.current === "connecting") {
        // Unexpected: the conversation is still open, so offer to carry on in text.
        setPhaseBoth("dropped");
        teardown();
      } else if (phaseRef.current === "ending") {
        setPhaseBoth("ended");
        teardown();
      }
    };
  }, [onServerMessage, setPhaseBoth, teardown]);

  const hangUp = useCallback(() => {
    const ws = socket.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      setPhaseBoth("ending");
      mic.current?.stop();
      player.current?.clear();
      ws.send(JSON.stringify({ type: "end" }));
    } else {
      setPhaseBoth("ended");
      teardown();
    }
  }, [setPhaseBoth, teardown]);

  const lastEndSignal = useRef(endSignal);
  useEffect(() => {
    if (endSignal !== lastEndSignal.current) {
      lastEndSignal.current = endSignal;
      hangUp();
    }
  }, [endSignal, hangUp]);

  const live = phase === "live";
  const ringScale = 1 + Math.min(micLevel * 6, 0.6);

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div
        ref={scroller}
        className="flex-1 space-y-3 overflow-y-auto overscroll-contain px-4 py-4"
        role="log"
        aria-live="polite"
        aria-label="Call transcript"
      >
        {phase === "idle" && (
          <div className="flex h-full flex-col items-center justify-center gap-2 px-6 text-center">
            <p className="font-medium text-neutral-900 dark:text-neutral-100">
              Talk it through instead of typing
            </p>
            <p className="text-sm text-neutral-500 dark:text-neutral-400">
              Your browser will ask for microphone access. You can interrupt the
              assistant any time, just start talking.
            </p>
          </div>
        )}
        {lines.map((line, i) => (
          <div
            key={i}
            className={`flex ${line.role === "user" ? "justify-end" : "justify-start"}`}
          >
            <p
              className={`max-w-[85%] rounded-2xl px-4 py-2 text-[15px] leading-relaxed ${
                line.role === "user"
                  ? "rounded-br-md bg-neutral-900 text-white dark:bg-white dark:text-neutral-900"
                  : "rounded-bl-md bg-neutral-100 text-neutral-900 dark:bg-neutral-800 dark:text-neutral-100"
              }`}
            >
              <span className="sr-only">
                {line.role === "user" ? "You: " : "Assistant: "}
              </span>
              {line.content}
            </p>
          </div>
        ))}
        {partial && (
          <div className="flex justify-end">
            <p className="max-w-[85%] rounded-2xl rounded-br-md border border-dashed border-neutral-300 px-4 py-2 text-[15px] text-neutral-500 italic dark:border-neutral-700 dark:text-neutral-400">
              {partial}
            </p>
          </div>
        )}
        {notice && (
          <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-900 dark:bg-amber-950/60 dark:text-amber-200">
            {notice}
          </p>
        )}
      </div>

      <div className="flex flex-col items-center gap-3 border-t border-neutral-200 px-4 py-4 dark:border-neutral-800">
        {(phase === "idle" || phase === "failed") && (
          <div className="flex flex-wrap items-center justify-center gap-3">
            <button
              type="button"
              onClick={() => void start()}
              className="rounded-full bg-neutral-900 px-5 py-2.5 text-sm font-medium text-white hover:bg-neutral-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-neutral-900 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
            >
              {phase === "failed" ? "Try again" : "Start call"}
            </button>
            <button
              type="button"
              onClick={onUseText}
              className="rounded-full px-4 py-2.5 text-sm font-medium text-neutral-600 hover:bg-neutral-100 dark:text-neutral-300 dark:hover:bg-neutral-800"
            >
              Type instead
            </button>
          </div>
        )}
        {(phase === "connecting" || live || phase === "ending") && (
          <div className="flex items-center gap-4">
            <span
              className="relative flex size-12 items-center justify-center"
              aria-hidden="true"
            >
              <span
                className="absolute inset-0 rounded-full bg-emerald-500/25 transition-transform duration-100"
                style={{ transform: `scale(${live ? ringScale : 1})` }}
              />
              <span className="relative size-4 rounded-full bg-emerald-500" />
            </span>
            <span className="text-sm text-neutral-600 dark:text-neutral-300">
              {phase === "connecting"
                ? "Connecting…"
                : phase === "ending"
                  ? "Ending…"
                  : "Listening"}
            </span>
            <button
              type="button"
              onClick={hangUp}
              disabled={phase === "ending"}
              className="rounded-full bg-red-600 px-5 py-2.5 text-sm font-medium text-white hover:bg-red-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-red-600 disabled:opacity-50"
            >
              End call
            </button>
          </div>
        )}
        {phase === "dropped" && conversationId.current && (
          <div className="text-center">
            <p className="mb-3 text-sm text-neutral-600 dark:text-neutral-400">
              Call dropped. Continue in text?
            </p>
            <button
              type="button"
              onClick={() =>
                conversationId.current &&
                onContinueInText(conversationId.current, linesRef.current)
              }
              className="rounded-full bg-neutral-900 px-5 py-2.5 text-sm font-medium text-white hover:bg-neutral-700 dark:bg-white dark:text-neutral-900"
            >
              Continue in text
            </button>
          </div>
        )}
        {phase === "ended" && (
          <div className="text-center">
            <p className="mb-3 text-sm text-neutral-600 dark:text-neutral-400">
              Call ended. Thanks for sharing your project.
            </p>
            <button
              type="button"
              onClick={onUseText}
              className="rounded-full bg-neutral-900 px-5 py-2.5 text-sm font-medium text-white hover:bg-neutral-700 dark:bg-white dark:text-neutral-900"
            >
              Start a new conversation
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
