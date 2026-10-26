"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import {
  EMAIL_KEY,
  TOKEN_KEY,
  claimWhenPaid,
  createCheckout,
  requestVerification,
} from "@/lib/api";
import { openCheckout } from "@/lib/paddle";

type Busy = "taster" | "checkout" | null;

export default function Landing() {
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState<Busy>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const remember = () => sessionStorage.setItem(EMAIL_KEY, email.trim());

  // The taster is booked by the voice page itself, which needs the microphone
  // permission anyway -- so this only carries the email across and hands over.
  function onTaster() {
    if (!email.trim()) return setError("Enter an email first.");
    setBusy("taster");
    setError(null);
    remember();
    router.push("/voice");
  }

  /** Swap a paid transaction for an access token, then go and talk. */
  async function unlock(transactionId: string, checkoutToken: string) {
    const claim = await claimWhenPaid(transactionId, checkoutToken);
    if (!claim.paid || !claim.access_token) {
      throw new Error("Could not confirm the payment. Get in touch and I will sort it.");
    }
    sessionStorage.setItem(TOKEN_KEY, claim.access_token);
    router.push("/voice?paid=1");
  }

  async function onCheckout() {
    if (!email.trim()) return setError("Enter an email first.");
    setBusy("checkout");
    setError(null);
    setNotice(null);
    try {
      remember();
      const checkout = await createCheckout(email.trim());

      // Already paid. The interview is not handed over on the strength of a
      // typed address -- anyone could type it. Send a link to the inbox that
      // owns it instead, and let them come back through /verify.
      if (checkout.already_paid && checkout.verification_required) {
        const { delivered } = await requestVerification(email.trim());
        setNotice(
          delivered
            ? `This address has already paid for an interview. I have emailed ${email.trim()} a link to pick up where you left off.`
            : // EMAIL_SENDER=console: claiming an email was sent would simply
              // be untrue, and the link is sitting in the server log.
              `This address has already paid for an interview. This server is not configured to send email (EMAIL_SENDER=console), so the link was written to the backend log instead — look for "EMAIL (not sent" in .dev/logs/backend.log.`,
        );
        setBusy(null);
        return;
      }

      // Payments are switched off on this deployment: the fee was waived and a
      // claimable transaction came back directly.
      if (checkout.already_paid) {
        if (!checkout.transaction_id || !checkout.checkout_token) {
          throw new Error(
            "This email has already paid, but no transaction is on file. Get in touch.",
          );
        }
        await unlock(checkout.transaction_id, checkout.checkout_token);
        return;
      }

      if (!checkout.transaction_id) throw new Error("Paddle returned no transaction.");
      if (!checkout.checkout_token) throw new Error("Paddle checkout could not be started.");

      // Paddle checkout is an overlay on this page, not a redirect. The
      // transaction was priced server-side; the browser only opens it.
      await openCheckout({
        token: checkout.client_token,
        environment: checkout.environment,
        transactionId: checkout.transaction_id,
        email: email.trim(),
        onComplete: (transactionId) => {
          unlock(transactionId, checkout.checkout_token!).catch((err) => {
            setError(err instanceof Error ? err.message : "Could not confirm the payment.");
            setBusy(null);
          });
        },
      });
      setBusy(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not start checkout.");
      setBusy(null);
    }
  }

  return (
    <main>
      <h1>Tell me about your project.</h1>
      <p className="lead">
        You talk. I listen, ask the awkward questions, and come back with a
        scoped PRD and a price range you can actually act on. No forms, no
        discovery deck, no three-week procurement dance.
      </p>

      {error && <div className="notice error">{error}</div>}
      {notice && <div className="notice">{notice}</div>}

      <label htmlFor="email">Your email</label>
      <input
        id="email"
        type="email"
        placeholder="you@company.com"
        value={email}
        autoComplete="email"
        onChange={(event) => setEmail(event.target.value)}
      />

      <div className="cards">
        <div className="card">
          <h2>Start free</h2>
          <ul>
            <li>A short taster call, capped at three minutes</li>
            <li>Enough to see how this works</li>
            <li>No card, one per person</li>
          </ul>
          <button onClick={onTaster} disabled={busy !== null}>
            {busy === "taster" ? "Opening…" : "Start free taster"}
          </button>
        </div>

        <div className="card">
          <h2>Book the full interview</h2>
          <ul>
            <li>A proper 45-minute conversation</li>
            <li>Scoped PRD, architecture sketch, milestones</li>
            <li>A price range, reviewed by a human before it reaches you</li>
          </ul>
          <button className="primary" onClick={onCheckout} disabled={busy !== null}>
            {busy === "checkout" ? "Opening checkout…" : "Book full interview"}
          </button>
        </div>
      </div>

      <p className="muted-small" style={{ marginBottom: "1.5rem" }}>
        The interview is a voice call in your browser — you will be asked for
        the microphone when it starts. Headphones are worth it.
      </p>

      <p className="muted-small">
        The taster cap is enforced on the server, not in your browser. Payments
        run through Paddle, which is the merchant of record and handles VAT.
        This deployment is in sandbox mode, so use card{" "}
        <code>4242 4242 4242 4242</code> with any future expiry and CVC.
      </p>
    </main>
  );
}
