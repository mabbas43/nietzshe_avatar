"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { VOICE_ENABLED, wakeApi } from "@/lib/api";

import { ChatView, type TranscriptLine } from "./ChatView";
import { VoiceView } from "./VoiceView";

/** Dispatch this on `window` to open the widget from anywhere on the page. */
export const OPEN_AGENT_EVENT = "open-agent";

export function AgentWidget() {
  const [open, setOpen] = useState(false);
  // The chat mounts on first open and then stays mounted, so minimising keeps the conversation.
  const [started, setStarted] = useState(false);
  const [active, setActive] = useState(false);
  const [endSignal, setEndSignal] = useState(0);
  const [mode, setMode] = useState<"text" | "voice">("text");
  // Bumped to remount the active view with a fresh conversation.
  const [viewKey, setViewKey] = useState(0);
  const [visitorSpoke, setVisitorSpoke] = useState(false);
  const [resume, setResume] = useState<
    { conversationId: string; lines: TranscriptLine[] } | undefined
  >(undefined);

  const switchTo = useCallback((next: "text" | "voice") => {
    setMode(next);
    setResume(undefined);
    setVisitorSpoke(false);
    setActive(false);
    setViewKey((k) => k + 1);
  }, []);

  const continueInText = useCallback(
    (conversationId: string, lines: TranscriptLine[]) => {
      setMode("text");
      setResume({ conversationId, lines });
      setVisitorSpoke(true);
      setViewKey((k) => k + 1);
    },
    [],
  );
  const launcher = useRef<HTMLButtonElement>(null);

  const show = useCallback(() => {
    setOpen(true);
    setStarted(true);
  }, []);

  const hide = useCallback(() => {
    setOpen(false);
    launcher.current?.focus();
  }, []);

  // Start waking the API while the visitor is still reading the page.
  useEffect(() => {
    void wakeApi();
  }, []);

  useEffect(() => {
    window.addEventListener(OPEN_AGENT_EVENT, show);
    return () => window.removeEventListener(OPEN_AGENT_EVENT, show);
  }, [show]);

  // On phones the panel covers the screen; stop the page behind it from scrolling.
  useEffect(() => {
    if (!open || !window.matchMedia("(max-width: 639px)").matches) {
      return;
    }
    const previous = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
    };
  }, [open]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        hide();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, hide]);

  return (
    <>
      {started && (
        <section
          role="dialog"
          aria-modal="false"
          aria-label="Chat with Muhammad's AI assistant"
          hidden={!open}
          className="fixed inset-0 z-50 flex h-dvh flex-col bg-white sm:inset-auto sm:right-6 sm:bottom-6 sm:h-[min(640px,calc(100dvh-3rem))] sm:w-[400px] sm:overflow-hidden sm:rounded-2xl sm:border sm:border-neutral-200 sm:shadow-2xl dark:bg-neutral-950 sm:dark:border-neutral-800"
        >
          <header className="flex items-center gap-3 border-b border-neutral-200 px-4 py-3 dark:border-neutral-800">
            <div
              aria-hidden="true"
              className="flex size-9 shrink-0 items-center justify-center rounded-full bg-neutral-900 text-sm font-semibold text-white dark:bg-white dark:text-neutral-900"
            >
              MA
            </div>
            <div className="min-w-0 flex-1">
              <h2 className="truncate text-sm font-semibold text-neutral-900 dark:text-neutral-100">
                Muhammad&apos;s AI assistant
              </h2>
              <p className="truncate text-xs text-neutral-500 dark:text-neutral-400">
                Tell it about your project. Muhammad follows up by email.
              </p>
            </div>
            {VOICE_ENABLED && mode === "text" && !visitorSpoke && !resume && (
              <button
                type="button"
                onClick={() => switchTo("voice")}
                className="flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium text-neutral-600 hover:bg-neutral-100 focus-visible:outline-2 focus-visible:outline-neutral-900 dark:text-neutral-300 dark:hover:bg-neutral-800"
              >
                <svg
                  viewBox="0 0 20 20"
                  fill="currentColor"
                  className="size-4"
                  aria-hidden="true"
                >
                  <path d="M7 4a3 3 0 0 1 6 0v6a3 3 0 1 1-6 0V4Z" />
                  <path d="M5.5 9.6a.75.75 0 0 0-1.5 0 6 6 0 0 0 5.25 5.95v1.7h-2a.75.75 0 0 0 0 1.5h5.5a.75.75 0 0 0 0-1.5h-2v-1.7A6 6 0 0 0 16 9.6a.75.75 0 0 0-1.5 0 4.5 4.5 0 0 1-9 0Z" />
                </svg>
                Talk instead
              </button>
            )}
            {active && (mode === "text" ? visitorSpoke : true) && (
              <button
                type="button"
                onClick={() => setEndSignal((n) => n + 1)}
                className="rounded-full px-3 py-1.5 text-xs font-medium text-neutral-600 hover:bg-neutral-100 focus-visible:outline-2 focus-visible:outline-neutral-900 dark:text-neutral-300 dark:hover:bg-neutral-800"
              >
                End chat
              </button>
            )}
            <button
              type="button"
              onClick={hide}
              aria-label="Minimise chat"
              className="flex size-8 items-center justify-center rounded-full text-neutral-500 hover:bg-neutral-100 focus-visible:outline-2 focus-visible:outline-neutral-900 dark:hover:bg-neutral-800"
            >
              <svg
                viewBox="0 0 20 20"
                fill="currentColor"
                className="size-5"
                aria-hidden="true"
              >
                <path d="M6.3 5.3a1 1 0 0 0-1.4 1.4L8.6 10l-3.7 3.3a1 1 0 1 0 1.4 1.4L10 11.4l3.7 3.3a1 1 0 0 0 1.4-1.4L11.4 10l3.7-3.3a1 1 0 0 0-1.4-1.4L10 8.6 6.3 5.3Z" />
              </svg>
            </button>
          </header>
          {mode === "text" ? (
            <ChatView
              key={viewKey}
              endSignal={endSignal}
              onActiveChange={setActive}
              onEnded={() => setActive(false)}
              onVisitorSpoke={() => setVisitorSpoke(true)}
              resume={resume}
            />
          ) : (
            <VoiceView
              key={viewKey}
              endSignal={endSignal}
              onActiveChange={setActive}
              onContinueInText={continueInText}
              onUseText={() => switchTo("text")}
            />
          )}
        </section>
      )}

      {!open && (
        <button
          ref={launcher}
          type="button"
          onClick={show}
          className="fixed right-4 bottom-4 z-40 flex items-center gap-2 rounded-full bg-neutral-900 py-3 pr-5 pl-4 text-sm font-medium text-white shadow-lg transition hover:bg-neutral-700 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-neutral-900 sm:right-6 sm:bottom-6 dark:bg-white dark:text-neutral-900 dark:hover:bg-neutral-200"
        >
          <svg
            viewBox="0 0 20 20"
            fill="currentColor"
            className="size-5"
            aria-hidden="true"
          >
            <path d="M10 2c4.4 0 8 3 8 6.8 0 3.7-3.6 6.7-8 6.7-.8 0-1.6-.1-2.3-.3L4 17c-.5.3-1.1-.2-.9-.7l.8-2.6C2.7 12.4 2 10.7 2 8.8 2 5 5.6 2 10 2Z" />
          </svg>
          Talk to my AI assistant
        </button>
      )}
    </>
  );
}
