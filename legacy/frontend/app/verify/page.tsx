"use client";

import { Suspense, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { EMAIL_KEY, TOKEN_KEY, confirmVerification } from "@/lib/api";

type State =
  | { kind: "working" }
  | { kind: "paid" }
  | { kind: "verified"; email: string }
  | { kind: "failed"; message: string };

function Verify() {
  const router = useRouter();
  const params = useSearchParams();
  const token = params.get("token");

  const [state, setState] = useState<State>({ kind: "working" });
  // React runs effects twice in development. Spending the link twice is
  // harmless -- it is idempotent until it expires -- but the second confirm
  // races the first and can overwrite a success with a stale result.
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return;
    started.current = true;

    if (!token) {
      setState({ kind: "failed", message: "This link is missing its token." });
      return;
    }

    confirmVerification(token)
      .then((result) => {
        if (result.email) sessionStorage.setItem(EMAIL_KEY, result.email);

        if (result.access_token) {
          sessionStorage.setItem(TOKEN_KEY, result.access_token);
          setState({ kind: "paid" });
          router.push("/voice?paid=1");
          return;
        }

        setState({ kind: "verified", email: result.email });
      })
      .catch((err) => {
        setState({
          kind: "failed",
          message:
            err instanceof Error ? err.message : "This link could not be used.",
        });
      });
  }, [token, router]);

  if (state.kind === "working") {
    return (
      <main>
        <h1>Checking your link…</h1>
        <p className="lead">One moment.</p>
      </main>
    );
  }

  if (state.kind === "paid") {
    return (
      <main>
        <h1>You are in.</h1>
        <p className="lead">Taking you to the call…</p>
      </main>
    );
  }

  if (state.kind === "verified") {
    return (
      <main>
        <h1>Address confirmed.</h1>
        <p className="lead">
          {state.email} is verified, but there is no interview booked against
          it yet.
        </p>
        <button className="primary" onClick={() => router.push("/")}>
          Book the full interview
        </button>
      </main>
    );
  }

  return (
    <main>
      <h1>That link did not work.</h1>
      <div className="notice error">{state.message}</div>
      <p className="muted-small">
        Links expire after a while and can only be used from the address they
        were sent to. Start again and I will send a fresh one.
      </p>
      <button onClick={() => router.push("/")}>Back to the start</button>
    </main>
  );
}

export default function VerifyPage() {
  // useSearchParams needs a Suspense boundary to prerender.
  return (
    <Suspense
      fallback={
        <main>
          <h1>Checking your link…</h1>
        </main>
      }
    >
      <Verify />
    </Suspense>
  );
}
