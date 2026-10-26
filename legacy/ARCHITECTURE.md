# Architecture

`digital-twin-agent` is an AI solutions consultant. It sells and runs a **voice**
discovery interview, then turns the transcript into a scoped PRD and a price
range, and hands an approve/reject package to a human operator.

The organising idea is a hard split between the **live call** and the **brain**:

> Nothing analytical happens while the lead is talking. The interviewer runs on
> OpenAI's Realtime model with two bookkeeping tools, no database and no
> pipeline. The LangGraph pipeline only wakes up once the call has ended.

Everything below follows from that split.

---

## 1. System context

```
   ┌──────────┐        ┌──────────────────┐        ┌──────────────────────┐
   │ Visitor  │        │  Next.js front   │        │  FastAPI backend     │
   │ (browser)│◀──────▶│  (Vercel)        │◀──────▶│  (container)         │
   └──────────┘        │  landing         │  CORS  │  gate · voice relay  │
        │              │  /voice          │   +WS  │  pipeline runner     │
        │              └──────────────────┘        └───────┬──────────────┘
        │                                                  │
        │  mic/speaker audio over WS /voice/stream          │
        ▼                                                  ▼
   ┌──────────────┐                                        │
   │ OpenAI       │◀── PCM16 audio, relayed both ways ──────┤
   │ Realtime     │    (gpt-realtime-2; our key, our clock) │
   └──────────────┘                                        │
                                                           │
   ┌──────────────┐  transaction.paid / .completed ────────▶│
   │ Paddle (MoR) │◀── create transaction ──────────────────┤
   └──────────────┘                                        │
                                                           │
   ┌──────────────┐                                        │
   │ Anthropic    │◀── structured generation (per node) ────┤
   └──────────────┘                                        │
   ┌──────────────┐                                        │
   │ Langfuse     │◀── traces (optional, fail-open) ────────┤
   └──────────────┘                                        │
   ┌──────────────┐                                        │
   │ Postgres     │◀── leads · interviews · proposals ──────┘
   └──────────────┘
```

Trust boundaries: **the browser is never trusted**. Tier, duration caps, paid
state and lead identity are all derived server-side from the database or from
a token we signed. The two inbound webhooks are the only other untrusted
entry points, and both are authenticated before anything is read from them.

---

## 2. Code map

| Path | Responsibility |
| --- | --- |
| `app/main.py` | FastAPI app, CORS, router wiring |
| `app/config.py` | All settings, `pydantic-settings`, `.env`-backed, `@lru_cache`d |
| `app/logging_config.py` | Console logging for `app`/`graph`/`db`/`evals` loggers |
| `app/routers/health.py` | `GET /health` liveness, `GET /ready` readiness (checks Postgres) |
| `app/routers/checkout.py` | Paddle transaction, Paddle webhook, claim + status |
| `app/routers/voice.py` | Booking (gated) and the `WS /voice/stream` relay |
| `app/routers/operator.py` | The review queue: read proposals, approve/reject, reprocess |
| `app/routers/voice.py` | Books a voice call (gated) and holds the browser's WebSocket |
| `app/config_check.py` | Startup validation of every setting; fatal in production |
| `app/services/ratelimit.py` | In-process per-IP limits on the endpoints that cost money |
| `app/services/entry.py` | **The entry gate** — lead resolution, tier policy, quota |
| `app/services/interviews.py` | Transcript persistence, background pipeline run, operator alert |
| `app/services/tokens.py` | HMAC-SHA256 entitlement tokens (not a login) |
| `app/services/voice.py` | **The voice call** — audio relay, transcript, stage coverage, the clock |
| `app/services/packs.py` | The client pack: evidence assembly, generation, retry, storage, recovery |
| `app/services/pack_render.py` | A stored pack as one self-contained page |
| `app/services/transcript.py` | Turn extraction and speaker-labelled rendering for the pipeline |
| `app/integrations/paddle_client.py` | Paddle Billing REST client + signature-verified events |
| `app/integrations/openai_realtime.py` | Realtime transport, session config, the nine stages, the two tools |
| `app/integrations/tavily_search.py` | MCP client for Tavily Search — HTTP or stdio, result normalising, CLI |
| `graph/` | LangGraph pipeline: transcript → PRD + price range |
| `graph/nodes.py` | Six nodes, the fit threshold, PRD rendering, price arithmetic |
| `graph/llm.py` | Model boundary: `AnthropicLLM`, `OpenAILLM`, deterministic `StubLLM` |
| `graph/pack.py` | Ten documents from one interview: the spec, the evidence block, the house-rule guard |
| `graph/tools.py` | In-process wrappers over the MCP servers' own code |
| `graph/tracing.py` | Langfuse spans; no-ops without keys |
| `mcp_servers/` | FastMCP servers `portfolio`, `crm`, `notify` |
| `mcp_servers/store.py` | Shared data access — one source for MCP and the pipeline |
| `data/` | Rate card and case studies: the numbers behind every quoted price |
| `db/` | SQLAlchemy models, engine/session factory, Alembic migrations |
| `prompts/` | One editable Markdown system prompt per node, read fresh per run |
| `evals/` | Five scenarios + acceptance gate, gate test, webhook replay |
| `frontend/` | Next.js 15 App Router: landing, interview room, voice call |
| `frontend/lib/voice.ts` | Mic capture → PCM16, playback queue, barge-in, the socket |

Dependency direction is one-way: `app` → `graph` → `db`/`app.config`. The graph
never imports a router; the routers never import LangGraph directly (only
`app/services/interviews.py` does).

---

## 3. Runtime flows

### 3.1 Entry gate — who gets which room

```
  /  (landing)
  ├─ "Start free"  → /voice
  │     POST /voice/session {email}
  │       → get_or_create_lead
  │       → resolve_policy  ──▶ taster: 180s cap
  │       → INSERT interviews(status="created", tier="taster", channel="voice")
  │       → { ticket, ws_path, tier, max_duration_seconds, stages }
  │
  ├─ second taster → 402 taster_exhausted
  │
  └─ "Book the full interview"
        POST /checkout → Paddle transaction (txn_…), priced server-side
              │ browser opens the Paddle.js overlay and pays
              ▼
        POST /paddle/webhook   (signature verified, idempotent)
              → leads.is_paid = true
              │
        overlay fires checkout.completed
              → POST /session/claim  (re-reads the transaction from Paddle,
              │                       can mark paid itself — race-safe;
              │                       polled, since Paddle settles a beat later)
              → access_token (HMAC, 24h, carries lead_id + tier)
              ▼
        /voice?paid=1 → POST /voice/session {access_token}
              → full call: 2700s cap
```

The cap is enforced in three server-side layers, none of them in the browser:

1. **Our clock ends the call.** `app/services/voice.py` counts the cap down on
   the server and closes the socket at zero. The browser is told the cap but is
   never trusted with it.
2. **Idle calls die fast.** Short absent/left timeouts on tasters, so an
   abandoned call stops billing.
3. **Quota.** `TASTER_MAX_PER_LEAD` taster calls per lead, ever, counted from
   the `interviews` table.

The countdown on the call page is cosmetic. Posting `max_duration_seconds` in
the request body changes nothing — the field is not read from input.

### 3.2 Interview → proposal

```
WS closes ──▶ VoiceInterview._finalise()   (off the event loop)
                 │
                 ├─ already recorded → DuplicateInterview, nothing runs
                 │
                 ├─ record_interview()  (sync, fast)
                 │     flatten turns → interviews.transcript
                 │     raw_payload ← findings, coverage, playback
                 │
                 └─ daemon thread
                        ▼
                  process_interview(interview_id)
                     opens its own DB session
                     ├─ graph.run(transcript)
                     ├─ INSERT proposals(...)
                     ├─ interviews.status = complete | declined | failed
                     ├─ notify_send_handoff(...)
                     └─ generate_quietly(...)  ← the ten-document pack
```

The pipeline runs off the socket's thread, so the lead is never held on model
latency while the page closes. Because `interviews.conversation_id` is unique, a
call cannot be recorded — and so cannot be processed — twice.

### 3.3 The pipeline

```
extract_requirements ─▶ assess_fit ─┬─ fit ≥ 0.5 ─▶ estimate_effort ─▶ price ─▶ draft_prd ─▶ END
                                    └─ fit < 0.5 ─▶ decline_referral ─────────────────────▶ END
```

State is a `TypedDict` with exactly seven keys (`graph/state.py`):
`transcript`, `requirements`, `fit_score`, `effort_estimate`, `price_range`,
`prd`, `decision`. `total=False`, because the decline branch never populates
pricing or the PRD.

**Where the model is, and is not, in charge.** The model writes prose and makes
judgement calls; code owns anything that has to be exact:

- **Price numbers** are computed in `graph/nodes.py:price` from
  `effort × rate card`, floored at the minimum engagement and always widened
  into a band. The model only writes the justification, so "never a firm
  number" is structural rather than a rule the prompt must keep remembering.
- **PRD section headings** are fixed in `render_prd`, so the eval checklist
  tests content rather than heading recall.
- **The 0.5 fit threshold** is a constant, and routing is a plain function.

**Model boundary.** `graph/llm.py` defines an `LLM` protocol with one method,
`structured(prompt_name, user, schema, context)`. Two implementations:
`AnthropicLLM` (`client.messages.parse`, adaptive thinking, typed output) and
`StubLLM` (deterministic heuristics over the transcript, no network, no
credentials). `LLM_PROVIDER=auto` picks the stub when `ANTHROPIC_API_KEY` is
absent — which is what makes `python -m evals.run` work on a fresh clone.

**Prompts** live as Markdown in `/prompts`, one per node, loaded fresh on every
run. Editing a prompt and re-running the evals needs no restart.

**Tracing** wraps the run as one Langfuse trace with a span per node. Without
keys every call is a no-op; telemetry failures are logged and swallowed.

### 3.4 Voice interview — the relay

```
POST /voice/session ─▶ resolve_policy() ─▶ record_conversation(channel="voice")
                                             │
                                             └─▶ ticket (HMAC, 5 min, names the interview)

WS /voice/stream?ticket=… ─▶ verify ─▶ status must still be "created" ─▶ one per interview
        │
        ├── browser  ──binary PCM16 24 kHz──▶  input_audio_buffer.append
        ├── browser  ◀──binary PCM16 24 kHz──  response.output_audio.delta
        ├── browser  ◀──JSON──  transcript · coverage · speech_started · notice
        │
        ├── tools    note_finding / record_playback ─▶ coverage ─▶ "still missing: …"
        └── clock    wrap-up note ─▶ hard close at the tier's cap
                                             │
                                    call ends │
                                             ▼
                              record_interview()   ← the same function the
                                             │       replay path calls
                                     thread   ▼
                                  process_interview(interview_id)
```

A live call and a replayed fixture converge on `record_interview()` and
`process_interview()`, so the pipeline cannot tell them apart — which is what
makes `scripts/replay.sh` worth trusting. The transcript is built from
the model's transcription events as they arrive, ordered by when each utterance
*began*, because the lead's transcription can land after the reply it prompted.

The relay is three asyncio tasks (browser→model, model→browser, clock) raced
with `FIRST_COMPLETED`; whichever finishes first ends the call, and the
`finally` block stores the transcript however it ended — hang-up, cap, dropped
connection, or a failure on either socket.

---

---

## 4. Data model

```
leads ──1:N──▶ interviews ──1:1──▶ proposals
```

**`leads`** — identity and payment state. `email` unique (nullable),
`is_paid`, `paid_at`, `amount_paid_cents`, `currency`, and the Paddle ids
(`paddle_customer_id`, `paddle_transaction_id`). This table is the sole
authority on entitlement. Note that `amount_paid_cents` records Paddle's
`grand_total`, which includes the tax Paddle collects and remits as merchant of
record — it is what the buyer paid, not what lands in the account.

**`interviews`** — one voice interview. `channel` is `voice` on everything new;
older rows may still say `video`, from when there was a second channel.
`conversation_id` **unique** (the key that stops one call being
processed twice), `transcript`, `raw_payload`
(JSONB on Postgres), `tier`, `max_duration_seconds`, `conversation_url`,
`expires_at`, and `status`: `created → received → processing → complete |
declined | failed`. `lead_id` is nullable so a callback for an unknown
conversation can still be recorded. A voice call stores its own
`voice_<uuid>` id in the same column, so both channels share one dedupe key;
its `raw_payload` also carries the discovery findings and stage coverage the
agent recorded during the call.

**`artifacts`** — the client pack: ten rows per interview (`number`, `slug`,
`title`, `summary`, `body` markdown, `unknowns`, `model`, `error`), unique on
`(interview_id, slug)` so a regeneration replaces rather than accumulates.
Cascade-deleted with the interview.

**`proposals`** — the approve/reject package: `prd` markdown, `fit_score`,
effort band, price band + currency, `decision` (`proceed` | `declined`),
`rationale`, `referral_note`, `alerted_at`.

UUID primary keys via `sqlalchemy.Uuid` (native `uuid` on Postgres, portable
elsewhere). Migrations are Alembic, in `db/migrations/versions/`; `env.py`
takes the URL from application settings, not from `alembic.ini`.

---

## 5. Security model

| Surface | Control |
| --- | --- |
| `POST /paddle/webhook` | HMAC-SHA256 over `"<ts>:<raw body>"` under `PADDLE_WEBHOOK_SECRET`, plus a 5-minute timestamp window for replay protection — no unauthenticated path, in any environment |
| `POST /voice/session`, `WS /voice/stream` | Same gate; the socket needs a 5-minute HMAC ticket naming an interview still in `created`, one live call per interview. The OpenAI key stays server-side and the call's duration is enforced by our clock, not the browser's |
| Access token | HMAC-SHA256 over compact JSON, 24h TTL, carries `lead_id` + `tier`. An entitlement claim, not a session/login. Nothing secret inside, so it is safe in a URL |
| Lead resolution in webhooks | Paddle `custom_data.lead_id` first, then the transaction id we stored at creation, then the customer's email fetched from Paddle — never a value the browser posted |
| Payment marking | Idempotent in both the webhook and the claim path |
| CORS | Explicit origin allow-list from `CORS_ORIGINS` |
| `/operator/*` | Bearer token (`OPERATOR_TOKEN`), constant-time compare; 503 when unset rather than open |
| `POST /voice/session`, `POST /checkout` | Per-IP hourly rate limit — both cost money downstream |
| Lead identity | An email is required; without one every call would mint a fresh lead with a null email and an untouched taster quota |

There is no inbound transcript webhook to authenticate: the call is a socket we
already hold, so the transcript never crosses a trust boundary on the way in.

---

## 6. Configuration

Every setting is an environment variable read through `app/config.py`
(`pydantic-settings`, `.env` supported, unknown keys ignored). `.env.example`
lists all of them. The groups: app identity/logging, model
(`LLM_PROVIDER`/`LLM_MODEL`/`ANTHROPIC_API_KEY`/`OPENAI_API_KEY`), the voice
interview (`OPENAI_REALTIME_MODEL` and its voice, transcription model, reasoning
effort and VAD eagerness), Tavily search, Postgres, Paddle (API key, webhook
secret, client token, environment, price or product), the entry gate
(taster/full caps and quota), `SESSION_TOKEN_SECRET`,
`PUBLIC_BASE_URL`/`CORS_ORIGINS`, and optional Langfuse keys.

---

## 7. Testing and evaluation

There is no pytest suite; the acceptance surface is six runnable scripts.

| Command | Proves |
| --- | --- |
| `python -m evals.run` | Five transcript scenarios through the pipeline against a checklist |
| `python -m evals.test_gate` | Whole entry flow — unpaid → taster → quota exhausted → checkout → signed webhook → full call → transcript → proposal → operator review — against a real database, with Paddle faked at the network boundary |
| `python -m evals.test_pack` | The client pack against the offline stub: evidence assembly, ten documents stored in order, single-document regeneration, a failing model costing one document rather than the pack, a failed document recovered by the retry, a pack that never landed found and rewritten by the recovery sweep, and the operator's read, render and pack-state paths |
| `python -m evals.test_search` | The Tavily Search MCP client against an in-process MCP server: refusal when unconfigured, argument pass-through, and the three answer shapes a search server can reply in |
| `python -m evals.test_voice` | A whole voice call against a fake Realtime server — booking, ticketing, the audio relay both ways, the transcript, the two tools, the cap, and the hand-off to the pipeline |
| `python -m evals.post_webhook` | The full seam: webhook → pipeline → Postgres → alert |

All exit non-zero on failure, so they are usable as CI gates as-is.

---

## 8. Deployment shape

- **Backend** — the `Dockerfile` builds a `python:3.12-slim` image with `uv`,
  dependency layer cached separately from source, and runs
  `uvicorn app.main:app` on `:8000`. Stateless apart from Postgres; the only
  in-process state is the `BackgroundTasks` queue.
- **Frontend** — Next.js 15 App Router, two client pages, one env var
  (`NEXT_PUBLIC_API_BASE`). Static/edge-friendly; Vercel is the intended host.
  Paddle.js is loaded at checkout time with the client token the API hands back,
  so there is no second payment env var to keep in sync across two deploys.
- **Database** — any managed Postgres 16. `alembic upgrade head` must run
  before the app serves traffic.
- **Inbound callbacks** — Paddle needs a publicly reachable HTTPS
  origin, so the backend cannot live behind a private network. Paddle also
  requires the frontend's domain to be approved in its dashboard before the
  checkout overlay will open there.

---

## 9. Resilience

Background work runs in-process, which is the right shape at this size but means
a crash between the webhook's `202` and the end of the pipeline would strand the
interview: nothing re-delivers a finished call, and the lead is not going to
hold it again. Two paths recover it.

**On boot**, `recover_and_process()` finds interviews that have a transcript but
no proposal — status `received` (the task never started) or `processing` (it
died mid-run) — resets them, and runs them sequentially. Deliberately
sequential: these are billable model runs, not something to fan out at startup.
Bounded by `RECOVER_STALLED_LIMIT`.

Two details make this safe in a real deployment:

- It runs in a **daemon thread**, not on the startup path. A backlog would
  otherwise hold the server in startup for minutes and trip the container
  healthcheck.
- It holds a **Postgres advisory lock** for the whole pass. The server runs
  several uvicorn workers and there may be several replicas; every one of them
  boots wanting to recover the same rows. Without the lock that means the same
  transcript through the pipeline N times, then a collision on the unique
  `proposals.interview_id`. A worker that does not get the lock skips, because
  another is already doing the work. The lock spans the runs as well as the
  sweep, so nobody can pick up a row that has been reset but not yet processed.

**The pack has the same problem, worse.** It is written last, after the
proposal is stored and the operator alerted, in a daemon thread that a redeploy
kills without ceremony — and because nobody is waiting on it, nothing notices
when ten documents quietly fail to appear. Two layers close that:

- **Within a run**, a document whose model call failed is written again before
  the pack is stored, `PACK_RETRIES` times. Most failures here are a rate limit
  or a dropped connection rather than anything about the evidence.
- **On boot**, `recover_packs()` runs after the pipeline sweep, under its own
  advisory lock. `find_packless()` asks the same question `_write_pack` does —
  a transcript, and a proposal that said proceed — and returns any interview
  with fewer than ten usable documents. It rewrites only what is absent or
  errored, so repairing one bad document costs one model call rather than ten.
  Bounded by `RECOVER_PACKS_LIMIT`. A declined lead is not "missing" a pack; it
  is correctly without one, and the sweep leaves it alone.

**On demand**, `POST /operator/interviews/{id}/reprocess` re-runs the pipeline
over a stored transcript, deleting any existing proposal first so a second run
replaces the first rather than accumulating alternatives. This is also how you
re-run after editing a prompt. `GET /operator/packs/missing` lists the
interviews whose pack never landed and `POST /operator/packs/recover` writes
them; the queue itself carries `pack_documents` / `pack_complete` per proposal,
so a missing pack is visible without opening the page and finding a 404.

Everything else is already idempotent: `conversation_id` is unique, the
Paddle unlock is idempotent on both the webhook and claim paths, and the
operator's decision is reversible.

## 10. Startup validation

Every credential defaults to an empty string, so without a check the first sign
of a missing key is a 500 from whichever endpoint needed it. `app/config_check.py`
turns that into one report at boot: fatal problems refuse to start when
`ENVIRONMENT` is production-like, and are logged loudly otherwise so a developer
can still boot with half the integrations unconfigured.

It covers the signing secret, provider/model coherence (including the silent
fall-through to the offline stub), the realtime and Paddle credentials, Paddle id
shapes (`pri_` vs `pro_`, a mistake the API would otherwise reject at checkout
time), sandbox-in-production, localhost leaking into a production deploy, and
whether the commercial figures in `data/` have been reviewed.

## 11. Current state and known gaps

1. **The commercial figures are samples.** `data/rate_card.json` and
   `data/case_studies.json` ship with placeholder numbers and carry
   `"reviewed": false`; the startup check warns while that is so. Every price
   the system quotes is computed from the rate card, and the case studies are
   cited by name in PRDs sent to leads.
2. **Email is claimed, not verified.** The taster quota binds to whatever
   address a visitor types. Rate limiting is what keeps that from being farmed;
   real verification would need an email provider, and none is configured.
3. **Rate limit counters are per process.** With several replicas the effective
   limit multiplies by the replica count. Moving to Redis is a change of
   backing store, not of shape — `RateLimiter` is the only class involved.
4. **Background work is still in-process.** The recovery paths above make it
   survivable rather than durable. Real volume wants a queue.
5. **No operator UI.** `/operator/*` is a JSON API; review happens over curl or
   whatever you point at it.
6. **The MCP servers are not reached over stdio by the pipeline.** They are
   implemented and runnable, and share their code with the in-process path, but
   `graph/tools.py` calls that code directly rather than paying for a subprocess
   per node. Switching to `langchain-mcp-adapters` stays an import change.
