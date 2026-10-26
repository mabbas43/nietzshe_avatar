export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000";

export type Tier = "taster" | "full";

/** The public terms. Identical for every caller, so it needs no token. */
export interface SessionStatus {
  taster_allowance: number;
  taster_seconds: number;
  full_seconds: number;
  fee_cents: number;
  currency: string;
}

/** The caller's own state. Needs an access token; says nothing about anyone else. */
export interface Me extends SessionStatus {
  email: string | null;
  verified: boolean;
  paid: boolean;
  taster_used: number;
  full_used: number;
}

export class ApiError extends Error {
  code: string;
  status: number;
  constructor(message: string, code: string, status: number) {
    super(message);
    this.code = code;
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: { "content-type": "application/json", ...(init?.headers ?? {}) },
  });

  if (!response.ok) {
    let code = "error";
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      const detail = body?.detail;
      if (typeof detail === "string") {
        message = detail;
      } else if (detail && typeof detail === "object") {
        code = detail.code ?? code;
        message = detail.message ?? message;
      }
    } catch {
      /* non-JSON error body; keep the status line */
    }
    throw new ApiError(message, code, response.status);
  }

  return response.json() as Promise<T>;
}

export const getStatus = () => request<SessionStatus>("/session/status");

export const getMe = (accessToken: string) =>
  request<Me>(`/session/me?access_token=${encodeURIComponent(accessToken)}`);

export interface VoiceStage {
  id: string;
  label: string;
}

export interface VoiceSession {
  interview_id: string;
  session_id: string;
  tier: Tier;
  max_duration_seconds: number;
  /** Short-lived, single-call ticket. Opens the WebSocket, nothing else. */
  ticket: string;
  ws_path: string;
  sample_rate: number;
  model: string;
  stages: VoiceStage[];
}

export const startVoiceTaster = (email: string) =>
  request<VoiceSession>("/voice/session", {
    method: "POST",
    body: JSON.stringify({ email }),
  });

export const startVoiceFull = (accessToken: string) =>
  request<VoiceSession>("/voice/session", {
    method: "POST",
    body: JSON.stringify({ access_token: accessToken }),
  });

export interface Checkout {
  /** Null when this address has already paid -- claim by email instead. */
  transaction_id: string | null;
  /** Public Paddle client-side token; safe in the browser. */
  client_token: string;
  environment: "sandbox" | "production";
  /** Only set when the Paddle account has a default payment link. */
  checkout_url: string | null;
  amount_cents: number;
  currency: string;
  already_paid: boolean;
  /** Proves this browser opened this checkout. Required to claim the result. */
  checkout_token: string | null;
  /** This address has paid before; it must be proven by email to claim again. */
  verification_required: boolean;
}

export interface Claim {
  paid: boolean;
  access_token: string | null;
  email: string | null;
}

export const createCheckout = (email: string) =>
  request<Checkout>("/checkout", {
    method: "POST",
    body: JSON.stringify({ email }),
  });

export const claimSession = (transactionId: string, checkoutToken: string) =>
  request<Claim>("/session/claim", {
    method: "POST",
    body: JSON.stringify({
      transaction_id: transactionId,
      checkout_token: checkoutToken,
    }),
  });

// --- email verification ---------------------------------------------------

/**
 * Ask for a sign-in link.
 *
 * Always resolves, whether or not the address is known -- the server
 * deliberately does not say, so that this cannot be used to read off who is a
 * customer. Tell the user to check their inbox either way.
 */
export interface VerifyRequested {
  sent: boolean;
  /**
   * False when the server is configured with EMAIL_SENDER=console, which logs
   * the link rather than sending it. Says nothing about the address -- it is a
   * property of the deployment, identical for every caller.
   */
  delivered: boolean;
}

export const requestVerification = (email: string) =>
  request<VerifyRequested>("/verify/request", {
    method: "POST",
    body: JSON.stringify({ email }),
  });

export interface Confirmed {
  email: string;
  verified: boolean;
  paid: boolean;
  access_token: string | null;
}

export const confirmVerification = (token: string) =>
  request<Confirmed>("/verify/confirm", {
    method: "POST",
    body: JSON.stringify({ token }),
  });

/**
 * Turn a paid Paddle transaction into an access token.
 *
 * Paddle.js reports `checkout.completed` as soon as the payment flow finishes
 * in the browser, which can be a moment before Paddle's backend settles the
 * transaction. The server refuses to issue a token until it is genuinely paid,
 * so poll rather than treating the first `paid: false` as a failure.
 */
export async function claimWhenPaid(
  transactionId: string,
  checkoutToken: string,
  { attempts = 6, delayMs = 1500 } = {},
): Promise<Claim> {
  let last: Claim = { paid: false, access_token: null, email: null };

  for (let attempt = 0; attempt < attempts; attempt++) {
    last = await claimSession(transactionId, checkoutToken);
    if (last.paid && last.access_token) return last;
    if (attempt < attempts - 1) {
      await new Promise((resolve) => setTimeout(resolve, delayMs));
    }
  }

  return last;
}

export const TOKEN_KEY = "dta.access_token";
export const TXN_KEY = "dta.transaction_id";
export const EMAIL_KEY = "dta.email";
