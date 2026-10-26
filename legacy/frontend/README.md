# Frontend

Minimal Next.js 15 (App Router) entry flow, deployed on Vercel.

| Route | Does |
| --- | --- |
| `/` | Landing page — "Start free" (taster) and "Book full interview" (opens the Paddle overlay) |
| `/voice` | The interview itself: a WebSocket voice call, the live transcript, and the nine-stage checklist beside it. Handles both the taster hand-off and the post-payment claim. |

## Run

```bash
npm install
cp .env.example .env.local     # point NEXT_PUBLIC_API_BASE at the backend
npm run dev
```

Needs the FastAPI backend running (see the root README). The backend's
`CORS_ORIGINS` must include this origin. The call needs microphone permission
and a backend with `OPENAI_API_KEY` set; the key itself never reaches the
browser, because the audio is relayed through `WS /voice/stream`.

## Deploy

Set the Vercel project root to `frontend/` and set `NEXT_PUBLIC_API_BASE` to the
deployed API. Add that same Vercel URL to the backend's `CORS_ORIGINS` and
`PUBLIC_BASE_URL`, **and** approve it in Paddle > Developer tools > Checkout
settings — Paddle.js will not open an overlay on an unapproved domain.

There is no Paddle env var here. The API returns its client token from
`POST /checkout`, so the sandbox/production switch lives in one place.

## How the gate looks from here

The frontend never decides the tier — it asks and renders what it is given. The
`max_duration_seconds` it displays is the cap the server is already counting
down; the countdown here is cosmetic, and editing it in devtools changes
nothing — the server closes the socket at zero either way.

The same holds for payment: the Paddle transaction is created and priced by the
API, and the browser only ever hands back its id. `POST /session/claim` re-reads
that transaction from Paddle before it issues an access token, so a made-up
transaction id gets nothing.
