"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { ChatView } from "./ChatView";

/** Dispatch this on `window` to open the widget from anywhere on the page. */
export const OPEN_AGENT_EVENT = "open-agent";

export function AgentWidget() {
  const [open, setOpen] = useState(false);
  // The chat mounts on first open and then stays mounted, so minimising keeps the conversation.
  const [started, setStarted] = useState(false);
  const [active, setActive] = useState(false);
  const [endSignal, setEndSignal] = useState(0);
  const launcher = useRef<HTMLButtonElement>(null);

  const show = useCallback(() => {
    setOpen(true);
    setStarted(true);
  }, []);

  const hide = useCallback(() => {
    setOpen(false);
    launcher.current?.focus();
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
            {active && (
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
          <ChatView
            endSignal={endSignal}
            onActiveChange={setActive}
            onEnded={() => setActive(false)}
          />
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
