import { initializePaddle, type Paddle } from "@paddle/paddle-js";

export type PaddleEnvironment = "sandbox" | "production";

/**
 * Paddle.js is initialised once per page load and reused.
 *
 * The completion handler is held in a module-level slot rather than passed to
 * `Checkout.open`, because Paddle delivers checkout events to the single
 * callback registered at initialise time.
 */
let paddlePromise: Promise<Paddle | undefined> | null = null;
let onCompleted: ((transactionId: string) => void) | null = null;

function load(token: string, environment: PaddleEnvironment) {
  if (!paddlePromise) {
    paddlePromise = initializePaddle({
      token,
      environment,
      eventCallback: (event) => {
        // Compared as a plain string so a rename of the library's event enum
        // cannot silently break the unlock.
        if (String(event?.name) === "checkout.completed") {
          const transactionId = event?.data?.transaction_id;
          if (transactionId) onCompleted?.(transactionId);
        }
      },
    });
  }
  return paddlePromise;
}

export interface OpenCheckoutOptions {
  token: string;
  environment: PaddleEnvironment;
  transactionId: string;
  /** Prefills the buyer's email in the overlay. */
  email?: string;
  onComplete: (transactionId: string) => void;
}

/**
 * Open the Paddle overlay for an already-created transaction.
 *
 * The transaction is built server-side, so the price, the currency and the
 * `lead_id` in `custom_data` are all fixed before the browser is involved --
 * nothing here is trusted by the backend beyond the transaction id.
 */
export async function openCheckout({
  token,
  environment,
  transactionId,
  email,
  onComplete,
}: OpenCheckoutOptions): Promise<void> {
  if (!token) {
    throw new Error(
      "No Paddle client token configured. Set PADDLE_CLIENT_TOKEN on the API.",
    );
  }

  const paddle = await load(token, environment);
  if (!paddle) throw new Error("Paddle.js failed to load.");

  onCompleted = onComplete;
  paddle.Checkout.open({
    transactionId,
    ...(email ? { customer: { email } } : {}),
  });
}
