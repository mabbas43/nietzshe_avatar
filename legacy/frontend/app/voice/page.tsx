"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import {
  ApiError,
  EMAIL_KEY,
  TOKEN_KEY,
  Tier,
  VoiceSession,
  VoiceStage,
  startVoiceFull,
  startVoiceTaster,
} from "@/lib/api";
import { ClosedEvent, Coverage, Line, VoiceCall } from "@/lib/voice";

type Phase = "idle" | "connecting" | "live" | "ended";

function mmss(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  return `${Math.floor(safe / 60)}:${String(safe % 60).padStart(2, "0")}`;
}

function Voice() {
  const params = useSearchParams();
  const [phase, setPhase] = useState<Phase>("idle");
  const [email, setEmail] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [tier, setTier] = useState<Tier>("taster");
  const [stages, setStages] = useState<VoiceStage[]>([]);
  const [coverage, setCoverage] = useState<Coverage>({});
  const [lines, setLines] = useState<Line[]>([]);
  const [level, setLevel] = useState(0);
  const [muted, setMuted] = useState(false);
  const [remaining, setRemaining] = useState(0);
  const [summary, setSummary] = useState<ClosedEvent | null>(null);
  const [typed, setTyped] = useState("");

  const call = useRef<VoiceCall | null>(null);
  const feed = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const stored = sessionStorage.getItem(EMAIL_KEY);
    if (stored) setEmail(stored);
  }, []);

  // Display only: the server ends the call at the cap whatever this says.
  useEffect(() => {
    if (phase !== "live") return;
    const id = setInterval(() => setRemaining((n) => (n > 0 ? n - 1 : 0)), 1000);
    return () => clearInterval(id);
  }, [phase]);

  useEffect(() => {
    feed.current?.scrollTo({ top: feed.current.scrollHeight, behavior: "smooth" });
  }, [lines]);

  // Leaving the page mid-call should still store the transcript.
  useEffect(() => () => call.current?.end(), []);

  const onLine = useCallback((line: Line) => {
    setLines((current) => {
      const index = current.findIndex((existing) => existing.id === line.id);
      if (index === -1) return [...current, line];
      const next = [...current];
      next[index] = line;
      return next;
    });
  }, []);

  async function begin() {
    setError(null);
    setNotice(null);
    setLines([]);
    setSummary(null);
    setPhase("connecting");

    try {
      const token = sessionStorage.getItem(TOKEN_KEY);
      const paid = params.get("paid") === "1" && token;

      let session: VoiceSession;
      if (paid) {
        session = await startVoiceFull(token!);
      } else {
        const address = email.trim();
        if (!address) throw new Error("Enter an email first.");
        sessionStorage.setItem(EMAIL_KEY, address);
        session = await startVoiceTaster(address);
      }

      setTier(session.tier);
      setStages(session.stages);
      setCoverage(
        Object.fromEntries(session.stages.map((stage) => [stage.id, ""])),
      );
      setRemaining(session.max_duration_seconds);

      const active = new VoiceCall({
        onReady: ({ maxSeconds }) => {
          setRemaining(maxSeconds);
          setPhase("live");
        },
        onLine,
        onCoverage: setCoverage,
        onNotice: setNotice,
        onLevel: setLevel,
        onClosed: (event) => {
          setSummary(event);
          if (event.coverage) setCoverage(event.coverage);
          setPhase("ended");
        },
        onError: setError,
      });

      call.current = active;
      await active.start(session.ws_path, session.ticket);
    } catch (err) {
      if (err instanceof ApiError) setError(err.message);
      else if (err instanceof DOMException) setError("No microphone. Allow access and try again.");
      else setError(err instanceof Error ? err.message : "Could not start the call.");
      setPhase("idle");
    }
  }

  function end() {
    call.current?.end();
  }

  function toggleMute() {
    const next = !muted;
    setMuted(next);
    call.current?.setMuted(next);
  }

  function send() {
    const text = typed.trim();
    if (!text) return;
    call.current?.say(text);
    setTyped("");
  }

  // "Inferred" is the agent reading between the lines, and "unconfirmed" is a
  // playback they never got to react to. Neither is an answer, so neither is
  // counted as one.
  const soft = new Set(["inferred", "unconfirmed"]);
  const answered = useMemo(
    () => stages.filter((stage) => coverage[stage.id] && !soft.has(coverage[stage.id])).length,
    [stages, coverage],
  );
  const guessed = useMemo(
    () => stages.filter((stage) => soft.has(coverage[stage.id])).length,
    [stages, coverage],
  );

  if (phase === "idle") {
    return (
      <main>
        <h1>Talk it through</h1>
        <p className="lead">
          A voice call with Abbas&apos;s digital twin. It asks what you are trying
          to fix, how the work runs today, and what it costs you — then writes it
          up. No video, no scheduling, no forms.
        </p>

        {error && <div className="notice error">{error}</div>}

        <div className="card" style={{ maxWidth: "30rem" }}>
          <label htmlFor="email">Your email</label>
          <input
            id="email"
            type="email"
            value={email}
            placeholder="you@company.com"
            onChange={(event) => setEmail(event.target.value)}
            onKeyDown={(event) => event.key === "Enter" && begin()}
          />
          <button className="primary" onClick={begin}>
            Start the call
          </button>
          <p className="muted-small" style={{ marginTop: ".9rem", marginBottom: 0 }}>
            Your microphone is used for the call and the conversation is
            transcribed. Headphones are worth it — the twin can hear itself
            otherwise.
          </p>
        </div>
      </main>
    );
  }

  return (
    <main>
      <div className="callbar">
        <div>
          <h1 style={{ fontSize: "1.4rem", marginBottom: ".2rem" }}>
            {phase === "ended" ? "Call ended" : "Live"}
          </h1>
          <span className={`pill ${tier}`}>{tier === "full" ? "Full interview" : "Taster"}</span>
        </div>
        {phase !== "ended" && (
          <div className="clock">
            <span className="dot" style={{ opacity: muted ? 0.25 : 0.35 + level * 0.65 }} />
            {mmss(remaining)}
          </div>
        )}
      </div>

      {error && <div className="notice error">{error}</div>}
      {notice && phase === "live" && <div className="notice info">{notice}</div>}
      {phase === "connecting" && <div className="notice info">Connecting…</div>}

      <div className="voice-grid">
        <section>
          <div className="feed" ref={feed}>
            {lines.length === 0 && (
              <p className="muted-small">
                {phase === "live"
                  ? "Listening. Say hello."
                  : "Nothing was said on this call."}
              </p>
            )}
            {lines.map((line) => (
              <p key={line.id} className={`line ${line.role}`}>
                <strong>{line.role === "assistant" ? "Twin" : "You"}</strong>
                {line.text}
                {!line.final && <span className="cursor" />}
              </p>
            ))}
          </div>

          {phase === "live" && (
            <>
              <div className="controls">
                <button onClick={toggleMute}>{muted ? "Unmute" : "Mute"}</button>
                <button className="danger" onClick={end}>
                  End the call
                </button>
              </div>
              <div className="typed">
                <input
                  value={typed}
                  placeholder="Or type instead of talking"
                  onChange={(event) => setTyped(event.target.value)}
                  onKeyDown={(event) => event.key === "Enter" && send()}
                />
              </div>
            </>
          )}

          {phase === "ended" && (
            <div className="notice ok">
              {summary?.status === "failed"
                ? "The call ended before there was anything to write up."
                : "That is being written up now — the problem as understood, what is in scope, what is not, and a price range. Abbas reviews it before it reaches you."}
            </div>
          )}
        </section>

        <aside className="card">
          <h2>What we have covered</h2>
          <p className="muted-small">
            {answered} of {stages.length}
            {guessed > 0 && ` · ${guessed} inferred, not answered`}
          </p>
          <ul className="stages">
            {stages.map((stage) => {
              const how = coverage[stage.id] ?? "";
              const state = how ? (soft.has(how) ? "soft" : "done") : "";
              return (
                <li key={stage.id} className={state}>
                  <span className="tick">{how ? (state === "soft" ? "~" : "✓") : "○"}</span>
                  {stage.label}
                  {state === "soft" && <em className="how">{how}</em>}
                </li>
              );
            })}
          </ul>
        </aside>
      </div>
    </main>
  );
}

export default function VoicePage() {
  return (
    <Suspense fallback={<main><p>Loading…</p></main>}>
      <Voice />
    </Suspense>
  );
}
