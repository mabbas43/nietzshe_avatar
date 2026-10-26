# digital-twin-agent

An AI solutions consultant. It interviews leads by **voice**, turns the
conversation into a scoped PRD and a price range, and hands an approve/reject
package to a human operator.

**Status: complete end to end.** The interview is a voice call on OpenAI's
Realtime model (`gpt-realtime-2`), relayed through the backend so the key, the
clock and the transcript all stay server-side. It runs a nine-part discovery;
the LangGraph pipeline runs afterwards, off the stored transcript; the result
lands in Postgres, in an operator review queue, and in a ten-document client
pack that is **mailed to the operator** as soon as it is written. The MCP
servers in `/mcp_servers` are implemented and share their data with the
pipeline.

Two things still need your input before this takes real money: the commercial
figures in `data/` are samples (every price is computed from them), and the
Paddle webhook secret can only be set once the backend has a public HTTPS host.
The startup check names both.

## Layout

| Path           | What lives there                                          |
| -------------- | --------------------------------------------------------- |
| `app/`         | FastAPI app — voice relay, Paddle webhook, API, `/health`  |
| `graph/`       | LangGraph pipeline — transcript to PRD + price range        |
| `mcp_servers/` | FastMCP servers: `portfolio`, `crm`, `notify` + shared store |
| `app/integrations/tavily_search.py` | MCP **client** for Tavily Search — the only reach onto the open web |
| `data/`        | Rate card and case studies — the numbers behind every price |
| `db/`          | SQLAlchemy models + Alembic migrations                     |
| `evals/`       | Five scenarios + the acceptance gate (`python -m evals.run`) |
| `prompts/`     | One editable Markdown prompt per pipeline node             |
| `frontend/`    | Next.js entry flow — landing, Paddle, the voice call |
| `docs/`        | Ten specs for the voice channel: discovery → PRD → design → evals → operations |

## Requirements

- Python 3.12
- [uv](https://docs.astral.sh/uv/)
- Postgres (only needed for migrations and DB-backed work; the API boots without it)

## Run

```bash
uv sync
cp .env.example .env      # fill in the keys you need
uv run uvicorn app.main:app --reload
```

Then:

```bash
curl localhost:8000/health
# {"status":"ok","app":"digital-twin-agent","environment":"development"}
```

Interactive API docs: <http://localhost:8000/docs>

## Running the whole thing locally

```bash
./dev.sh              # Postgres + migrations + backend + frontend
./dev.sh --stop       # stop what it started
```

Payments are forced off in this mode: `/checkout` waives the fee and marks the
lead paid, so the full-interview path is reachable without any Paddle
credentials. The app is on <http://localhost:3000>, the interview itself on
<http://localhost:3000/voice>, the API docs on <http://localhost:8000/docs>, and
logs land in `.dev/logs/`.

**Nothing here needs a public URL.** The browser holds a WebSocket to this
backend and the transcript is captured as it is spoken, so a laptop is enough to
run the whole flow.

### Driving the pipeline without holding a call

A real call takes as long as a real call. To exercise everything behind it —
pipeline, Postgres, operator alert, client pack — feed it a fixture transcript
instead:

```bash
./scripts/replay.sh              # good fit  -> PRD + price range + ten documents
./scripts/replay.sh decline      # bad fit   -> referral, no PRD, no pack
```

Each run uses a fresh `conversation_id`, so it is repeatable. It prints the
interview, the proposal, the price band and the pack that landed. Only Postgres
has to be up; the backend does not.

### Working the operator queue

```bash
./scripts/queue.sh                          # what is awaiting a decision
./scripts/queue.sh <proposal_id>            # one proposal in full, PRD included
./scripts/queue.sh <proposal_id> approve "Booked for the 14th."
./scripts/queue.sh <proposal_id> reject  "Out of wheelhouse."
```

### Unit tests

```bash
uv sync --group dev
uv run pytest                      # the whole suite, ~6s
uv run pytest tests/test_entry.py  # one file
```

Fast, hermetic, and safe to run anywhere: the suite builds its own throwaway
SQLite database from the real models, stubs the model provider, and makes no
network calls. It covers the security-critical boundaries — signed tokens and
their audiences, the entry gate and both quotas, Paddle webhook signature
verification, who may claim a paid interview, and the operator bearer token.

Two files are worth knowing about:

- `tests/test_entitlement.py` walks the attack that `/checkout` and
  `/session/claim` used to allow — knowing a customer's address was enough to
  spend their interview — and asserts each step of it is now closed.
- `tests/test_operator_auth.py` is parametrised over every `/operator` route,
  so a route added without `require_operator` fails the suite rather than
  shipping open.

These run on every push; see `.github/workflows/ci.yml`.

### Acceptance tests

Slower, and they need real infrastructure — a database, sometimes a model.
Not run in CI.

```bash
uv run python -m evals.run         # the pipeline, five scenarios
uv run python -m evals.test_gate   # the entry gate, against a real database
uv run python -m evals.test_voice  # the voice interview, against a fake Realtime server
uv run python -m evals.test_search # the Tavily Search client, against an in-process MCP server
uv run python -m evals.test_pack   # the ten-document client pack and its recovery, against the offline stub
```

`test_gate` writes to whatever `DATABASE_URL` points at and does not clean up
after itself — point it at a scratch database, never a real one. It also runs
its own recovery sweep, so run it with `./dev.sh --stop` first: a server booted
against the same database races it with the startup recovery pass and the two
concurrency checks fail for reasons that are not bugs.

## live-light, brain-offline

The split: **nothing analytical happens during the call.**

```
  browser                    this service                    openai realtime
  ───────                    ────────────                    ───────────────
  POST /voice/session ─────▶ gate ▸ interview row ▸ ticket
        ◀────────────────── ticket + the nine stages
  WS /voice/stream ────────▶ verify ticket ────────────────▶ session.update
   mic ▸ PCM16 24 kHz ─────▶ relay ──────────────────────▶ input_audio_buffer
   speaker ◀── PCM16 ─────── relay ◀────────────────────── response.output_audio
   transcript, coverage ◀─── record ◀──────────────────── transcripts, tool calls
                             │
                   call ends │  (they hang up, or our clock runs out)
                             ▼
                     save transcript
                             │
             background task │
                             ▼
       LangGraph ──▶ Postgres ──▶ operator alert ──▶ ten-document client pack
                                                              │
                                                              ▼
                                                    emailed to the operator
```

On the call the agent has two tools and both are bookkeeping. No LangGraph, no
MCP, no rate card, no database — see `prompts/voice_interviewer.md`, which is the
whole interviewer as editable prose and is instructed never to price on the
call. Everything analytical happens once the socket closes, so the lead is never
waiting on a model that is not the one talking to them.

### Endpoints

| Route | Does |
| --- | --- |
| `POST /checkout` | Creates a Paddle transaction for the interview fee, and returns the id the browser opens |
| `POST /paddle/webhook` | Marks the lead paid on payment success, unlocking the full interview |
| `POST /session/claim` | Exchanges a paid transaction **plus its checkout token** for an access token |
| `POST /verify/request` | Mails a sign-in link. Answers the same for a known and an unknown address |
| `POST /verify/confirm` | Spends the link, proves the address, returns the entitlement it unlocks |
| `GET /session/status` | The public terms: taster length, interview length, fee. Same for everyone |
| `GET /session/me` | The caller's own state. Needs an access token |
| `POST /voice/session` | Books the interview at the tier the gate allows, returns a short-lived socket ticket |
| `WS /voice/stream` | The voice call itself: audio up, audio down, transcript and stage coverage as JSON |
| `GET /operator/proposals` | The review queue, filterable by decision |
| `GET /operator/proposals/{id}` | One proposal in full: PRD, rationale, transcript, lead score, the note drafted for the lead |
| `POST /operator/proposals/{id}/decision` | Approve or reject |
| `POST /operator/interviews/{id}/reprocess` | Re-run the pipeline over a stored transcript |
| `GET /operator/interviews/{id}/pack` | The ten documents written from that interview |
| `GET /operator/interviews/{id}/pack.html` | The same pack as one page, ready to send |
| `POST /operator/interviews/{id}/pack/regenerate` | Rewrite the pack, or named documents in it |
| `POST /operator/interviews/{id}/pack/send` | Mail the pack now; `?force=true` re-sends a delivered one |
| `POST /operator/interviews/{id}/client-note/send` | Mail **the lead** their note; `?force=true` re-sends a sent one |
| `GET /operator/interviews/stalled` | Interviews with a transcript but no proposal |
| `GET /health` | Liveness — never touches Postgres |
| `GET /ready` | Readiness — checks Postgres, 503 when it is unreachable |

The `/operator/*` routes need `Authorization: Bearer $OPERATOR_TOKEN`. With no
token configured they return 503 rather than defaulting to open.

One call is recorded once: `interviews.conversation_id` is unique, so a second
attempt to record the same conversation is refused rather than running the
pipeline twice.

## The voice interview

`/voice` in the frontend, and a call that runs on OpenAI's Realtime model —
`gpt-realtime-2`, with `gpt-live-transcribe` transcribing the lead. It is the
only interview channel: a transcript in Postgres, the pipeline behind it, a
proposal in the operator queue, a pack for the lead.

**The audio goes through the server on purpose.** The browser could hold a
WebRTC connection straight to OpenAI with an ephemeral key, and it would sound
marginally better. It would also hand the browser two things this product cannot
give away: the clock — an unpaid taster is capped, and a cap the client enforces
is not a cap — and the transcript, which is what the pipeline scopes and what the
operator prices. So the key stays on the server, the call ends when
`app/services/voice.py` says it ends, and the transcript is recorded as it is
spoken rather than reported afterwards by the page.

### What the agent is actually doing

`prompts/voice_interviewer.md` is the whole interviewer, editable as prose. It
runs a nine-part discovery and is told to keep talking to about a quarter of the
call:

1. **who** — their role, what their team owns, who signs off
2. **problem** — the problem under the solution they arrived with
3. **workflow** — how the work runs today, step by step, system by system
4. **quantify** — volume, time, error rate, headcount, money, budget shape
5. **outcome** — the observable state of the world once it works
6. **constraints** — systems, data, compliance, deadlines, who maintains it
7. **priorities** — must-have versus nice-to-have, and what is explicitly out
8. **assumptions** — one of their assumptions, said out loud and pushed on
9. **playback** — the scope read back, and their correction

It has two tools, and both are bookkeeping: `note_finding(stage, finding, …)`
and `record_playback(…)`. Nothing analytical runs during the call — no
LangGraph, no MCP, no rate card. What the tools buy is that the server can
answer every finding with *what is still missing*, mid-call, while there is
still time to ask. That is also what fills the checklist beside the transcript
in the browser, and what the operator sees in `interviews.raw_payload`.

The price rule is absolute: no number on the call, ever, and the budget question
asked early as a fit check instead.

### The clock

There is no room to configure, only a socket we hold — so the cap is a task in
the relay. At `VOICE_WRAP_UP_SECONDS` before the end (or a third of the way in,
whichever is sooner) the agent is quietly told how long is left and which stages
are still missing, and told to get to the playback. At zero the socket closes
and the transcript is saved. A browser can raise neither.

### Trying it without a microphone

The call takes typed input too — the box under the transcript — and typed lines
join the transcript like spoken ones. Useful for driving the whole flow from a
laptop with no headset, and for seeing what the agent does with an answer.

## The client pack

Every interview that the pipeline says to proceed with produces **ten documents
for that lead**, written from their own transcript:

| # | Document | # | Document |
| --- | --- | --- | --- |
| 1 | Discovery and requirements | 6 | Evaluation |
| 2 | Product requirements | 7 | Security and deployment |
| 3 | AI system spec | 8 | Implementation |
| 4 | System design | 9 | Testing and acceptance |
| 5 | Data specification | 10 | Operations and documentation |

One model call per document, three at a time, off the back of the pipeline run
— after the proposal is stored and the operator alerted, so a slow pack never
delays the thing a human is waiting for and a failed one never costs anyone the
proposal. A declined lead gets a referral note, not ten documents about a system
nobody will build.

The briefs live in `prompts/pack/` as editable prose, one per document. They
share a set of house rules the generated pack has to obey:

- **Provenance on every claim about the lead's world** — `stated` when they said
  it, `inferred` when the interviewer worked it out, `assumed` when it is our
  experience. Our own design choices need no source; an unmarked assumption
  about *their* operation is the dangerous one.
- **No price anywhere except document 8**, which carries the reviewed band
  exactly as the pipeline produced it. `graph.pack.check_house_rules` logs a
  warning if any other document quotes a figure.
- **Never invent a fact.** A thin interview produces a visibly thin pack, and
  says what it could not settle.

```bash
# what the operator gets
curl -H "Authorization: Bearer $OPERATOR_TOKEN" \
     localhost:8000/operator/interviews/<id>/pack | jq '.documents[].title'

# the same thing as a page, ready to send once approved
open localhost:8000/operator/interviews/<id>/pack.html
```

Every document says what it could not settle; the page collects those into one
list, which is usually the most useful part of the pack.

### Delivery

A pack that exists only as rows in Postgres has not been delivered. When one is
written whole, it is **mailed to `OPERATOR_EMAIL`** as the last step of the same
background run:

| Part | What it is |
| --- | --- |
| Body | The decision, the band, the **lead score** (fit / budget / urgency, with the reasoning), every document with its one-line summary, and the deduplicated list of what the pack could not settle. Plain text and HTML. |
| `00-lead-score.md` | The three axes with the quoted evidence behind each. What you read first. |
| `00-scoped-prd.md` | The pipeline's own PRD — the reviewed price band, and the **architecture diagram**. |
| `01-…` … `10-…` | The ten pack documents, numbered so they read in order. |

Everything is attached as **loose Markdown** — nothing rendered, nothing
zipped. It is the form you want if any of it is going to be edited and sent on,
and an attachment you can read in the mail client is one you actually read.

Architecture diagrams travel as ` ```mermaid ` fenced blocks inside the
Markdown (`00-scoped-prd.md` and `04-system-design.md`). No mail client draws
them; GitHub, any Markdown editor and [mermaid.live](https://mermaid.live) all
do, which is where you would edit one anyway. A diagram that does not parse is
dropped rather than shipped broken — see `graph/mermaid.py` for why.

```bash
EMAIL_SENDER=smtp          # console logs the mail; it does not send it
SMTP_HOST=smtp.gmail.com   # + SMTP_USERNAME and an app password
EMAIL_FROM=you@gmail.com
OPERATOR_EMAIL=you@gmail.com
```

Three rules hold this together:

- **A pack with a hole in it is not sent.** A failed document leaves delivery to
  the recovery sweep, so the operator's one copy is never the broken one.
- **Nothing claims a delivery that did not happen.** Under `EMAIL_SENDER=console`
  the mail is logged and `interviews.pack_emailed_at` stays null — an operator
  told a pack was sent stops looking for it.
- **A pack written but never sent is found again.** `recover_deliveries` runs at
  startup, after the pack sweep, for exactly the rows a redeploy interrupted
  between writing and sending.

```bash
# send one now (force=true re-sends one that already went)
curl -X POST -H "Authorization: Bearer $OPERATOR_TOKEN" \
     localhost:8000/operator/interviews/<id>/pack/send | jq
```

The review queue carries `pack_emailed_at` and `pack_email_error` on every row,
so a delivery that failed is visible without opening anything.

### Lead score

Three axes, for deciding what to do with the week:

| Axis | Where it comes from |
| --- | --- |
| **fit** | `assess_fit` — the same score that routes the pipeline, not a second opinion |
| **budget** | `score_lead` — can they pay for what they just described |
| **urgency** | `score_lead` — what actually happens to them if this slips |

**An axis that was never established comes back `null`, and stays `null`.** An
interview that never reached money scores budget as *unknown*, not `0.0` — the
two look identical once a number is written down, and a guessed budget is the
single hardest thing for an operator to spot. `priority` is the mean of
whatever *was* established, so an unknown axis does not drag a good lead down.

Only the proceed branch is scored; a declined lead gets a referral note
instead. `budget_score` and `urgency_score` are denormalised onto `proposals`
for sorting, and the full thing with its quoted evidence lives in `lead_score`.

## The lead's own note

The one message in this system that reaches someone other than you, and the
only one sent without a human reading it first. It goes out right after the
proposal is stored — before the pack, because the lead has been waiting since
they hung up and the pack is ten model calls nobody is holding the line for.

It says: thanks, here is what I understood, tell me if I got it wrong, you will
hear back within `CLIENT_EMAIL_TURNAROUND`. That is all. A misunderstanding
caught the same day is free; found after the scope is written it costs a
rewrite.

```bash
CLIENT_EMAIL_ENABLED=true          # off by default — it reaches a third party
CLIENT_EMAIL_FROM_NAME=Abbas       # or it goes out unsigned, which reads as automated
CLIENT_EMAIL_REPLY_TO=you@real.tld # it asks for a reply; EMAIL_FROM is usually no-reply
```

**It can never carry a price.** The model writes three fields — an opening, a
few recap bullets, an invitation to correct — and is handed no band to quote.
The greeting, the turnaround line and the sign-off are rendered by code. That
makes "no unreviewed number reaches a lead" a property of what the note is made
of, not a rule the prompt has to keep remembering.

Who does *not* get one:

- **a declined lead** — they get a referral note, written and sent by you, not
  a cheerful "I'll be in touch" about work you are not taking;
- **an address nobody proved.** A free taster needs only a typed-in email to
  start, so `CLIENT_EMAIL_REQUIRE_PROVEN_ADDRESS` (on by default) requires
  either a clicked verification link or a paid interview. Without it the taster
  is a way to make this service mail a stranger.

The same honesty rules as the pack: a note logged by the console sender is not
recorded as sent, and `recover_notes` runs at startup for anything a redeploy
interrupted between drafting and sending.

```bash
# send one now (force=true re-sends one that already went)
curl -X POST -H "Authorization: Bearer $OPERATOR_TOKEN" \
     localhost:8000/operator/interviews/<id>/client-note/send | jq
```

`client_emailed_at` and `client_email_error` sit on every queue row, and the
detail view carries `client_note` — what was drafted, worth reading before you
press send.

## Web search

`app/integrations/tavily_search.py` is a **client** for Tavily's MCP server, not
another server of ours. Everything in `/mcp_servers` is our own data — the rate
card, the case studies, the CRM. What a lead's market looks like, who else
builds the thing they are asking for, and what a named vendor actually does are
not ours, and that is the whole reason this exists.

```bash
export TAVILY_API_KEY=tvly-...
uv run python -m app.integrations.tavily_search "who automates order entry for distributors"
uv run python -m app.integrations.tavily_search --news "wholesale distribution software"
uv run python -m app.integrations.tavily_search --context "how distributors process email orders"
```

Two transports. By default we talk to Tavily's hosted server at `TAVILY_MCP_URL`
(the key is appended as `?tavilyApiKey=…`, which is what that endpoint reads);
clear the URL to start one ourselves over stdio with `npx -y tavily-mcp`, which
needs Node on the host. `--news` is the same `tavily_search` tool with
`topic=news`; `--context` runs an advanced-depth search and renders the
extracted passages as prose, ready to go straight into a prompt.

It is **not on the live-call path**. Search is seconds of latency and a billed
query per call; the interview stays brain-offline. Unconfigured, every call
raises rather than returning an empty list, so a caller can never read "not set
up" as "nothing found".

## The payment gate

Unpaid visitors get a capped taster. Paid ones get the full interview. The tier
is decided from the database — never from the request body.

An address is typed, never proven, so it is not by itself a key to anything.
Two rules follow, and between them they are the gate:

- **A fresh payment is claimed by the browser that made it.** `/checkout`
  issues a `checkout_token` alongside the transaction, and `/session/claim`
  wants both. Holding a transaction id is not enough.
- **A stored entitlement is claimed by email.** `/checkout` never returns a
  paid lead's transaction id; it says `verification_required` and the customer
  clicks a link sent to the address that owns the interview.

Every token is signed for one audience — `verify`, `access`, `checkout`,
`ticket` — and checked against it, so an emailed link cannot be spent as an
entitlement and a five-minute call ticket cannot be replayed as either.

```
  /                          POST /checkout ──▶ Paddle transaction (txn_…)
  ├─ "Start free"                                     │
  │    └─ /voice ▸ POST /voice/session {email}        │ Paddle.js overlay, pays
  │         └─ taster call, capped at 3 min           ▼
  │                                        POST /paddle/webhook
  └─ second taster ──▶ 402 taster_exhausted     (signature verified)
                                                      │ lead.is_paid = true
                                                      ▼
                                              POST /session/claim
                                                    └─ access_token
                                                            │
                            /voice?paid=1 ▸ POST /voice/session {access_token}
                                                    └─ full call, 45 min
```

### How the free-minute cap is actually enforced

Three layers, all server-side. **None of them is in the browser.**

1. **The clock is ours.** The cap is counted down in `app/services/voice.py`,
   on this server, and the socket is closed when it runs out. The browser is
   told the cap but is never trusted with it. This is the layer that stops the
   meter.
2. **Idle calls die fast.** A taster gets a short absent/left timeout, so an
   abandoned call shuts down in seconds instead of sitting open and billable.
3. **Quota.** One lead gets `TASTER_MAX_PER_LEAD` taster calls, ever, counted
   from the `interviews` table. Without this the cap is only per-call and a
   tire-kicker could reopen forever.

The countdown on the call page is cosmetic. Editing it, or posting
`max_duration_seconds` in the request body, changes nothing — the field is not
read from input.

| | Taster | Full |
| --- | --- | --- |
| Cap | `TASTER_MAX_SECONDS` (180) | `FULL_MAX_SECONDS` (2700) |
| `participant_absent_timeout` | 60s | 300s |
| `participant_left_timeout` | 20s | 60s |
| Allowance | `TASTER_MAX_PER_LEAD` (1), ever | unlimited once paid |

### Paddle

Paddle is the **merchant of record**: it is the seller, and it registers,
collects and remits VAT/sales tax itself. That is the main reason to pick it
over Stripe, and it is also why `grand_total` on a transaction is larger than
what reaches you.

Checkout is an **overlay, not a redirect**. The server creates a transaction and
returns its id; the browser opens it with Paddle.js. The price, the currency and
the `lead_id` in `custom_data` are all fixed server-side before the browser is
involved.

`transaction.paid` and `transaction.completed` both unlock, and only when the
transaction status is `paid` or `completed`. Signatures are HMAC-SHA256 over
`"<ts>:<raw body>"` under `PADDLE_WEBHOOK_SECRET`, with the timestamp checked
against a five-minute window so a captured request cannot be replayed. There is
no unauthenticated path, in any environment. Marking a lead paid is idempotent,
so redelivery is safe.

`POST /session/claim` re-reads the transaction from Paddle and can mark the lead
paid itself. Paddle.js reports `checkout.completed` in the browser a moment
before the transaction settles, so the frontend polls this endpoint; the webhook
stays the source of truth and both paths are idempotent.

It also requires the `checkout_token` that `/checkout` returned, and checks that
the token and the transaction name the same lead. A transaction id passes
through a browser, an overlay and Paddle's own emails, so on its own it is not
evidence of anything.

### Coming back later

A customer on a new device has no checkout token, so they verify instead:
`POST /verify/request` mails a link, `POST /verify/confirm` spends it and
returns an access token if that lead has paid. The request endpoint answers
`{"sent": true}` for an address it has never seen — saying otherwise would make
it a customer list readable one address at a time — and it does not create a
lead row, so it cannot be used to fill the table.

Sending is pluggable (`EMAIL_SENDER`): `console` logs the link, which is what a
local run wants, and `smtp` sends it over the standard library, with an
optional HTML alternative and attachments — which is what [the pack](#delivery)
rides on. `config_check` refuses to boot production on `console`, because the
recovery path would silently not exist and no pack would ever reach you.

**Dashboard setup**, all under Paddle > Developer tools:

1. *Authentication* → an API key (`PADDLE_API_KEY`) and a client-side token
   (`PADDLE_CLIENT_TOKEN`, public — it is served to the browser).
2. *Notifications* → a destination pointing at
   `https://your.host/paddle/webhook`, subscribed to `transaction.paid` and
   `transaction.completed`. Its secret key is `PADDLE_WEBHOOK_SECRET`.
3. *Checkout settings* → approve the domain the overlay runs on, and set a
   default payment link. Without an approved domain Paddle.js refuses to open.
4. Catalog → a one-time price for the interview fee; paste its `pri_…` id into
   `PADDLE_PRICE_ID`. (Leave it blank and set `PADDLE_PRODUCT_ID` instead to
   build the line item from `INTERVIEW_FEE_CENTS`.)

Sandbox is a separate account at `sandbox-vendors.paddle.com` with its own keys;
`PADDLE_ENVIRONMENT=sandbox` points both the API client and Paddle.js at it.

## The pipeline

```
extract_requirements -> assess_fit -+-> score_lead -> estimate_effort -> price
                                    |      -> draft_prd -> draft_client_note -> END
                                    |
                                    +-> decline_referral -> END        (fit < 0.5)
```

| Node | Does |
| --- | --- |
| `extract_requirements` | Problem, scope in/out, functional + non-functional requirements, unknowns |
| `assess_fit` | Scores 0-1 against the AI/agents/backend wheelhouse and sets the decision |
| `score_lead` | Budget and urgency, to sit beside fit. `null` when the call never established one |
| `estimate_effort` | Rough working days, as a band per workstream |
| `price` | A **range**, labelled "estimate, final on my review" |
| `draft_prd` | Clarified problem, scope, requirements, architecture sketch **+ mermaid diagram**, assumptions, open questions, milestones, price range, risks |
| `draft_client_note` | The short note for the lead. Three fields, no price, no dates |
| `decline_referral` | Polite pass with a referral. Terminal — no PRD, no price. |

`score_lead` and `draft_client_note` sit on the proceed branch only, and
neither raises: a failed score degrades to *unknown* and a failed note means
the lead simply gets none. Both are courtesies around the proposal, and losing
one must not cost the work itself.

Run one transcript:

```python
from graph import run

result = run(transcript)
result["decision"].status   # "proceed" | "declined"
result["fit_score"]         # 0.0 - 1.0
result["prd"]               # markdown, or absent on a decline
```

State is a `TypedDict` (`graph/state.py`) with exactly seven keys: `transcript`,
`requirements`, `fit_score`, `effort_estimate`, `price_range`, `prd`, `decision`.

### Where the model is and is not in charge

The model writes prose and makes judgement calls. Code owns anything that has to
be exact:

- **Price numbers** are computed from effort x the rate card, then rendered.
  The model only writes the justification, so "never a firm number" is
  structural rather than a rule the prompt has to keep remembering.
- **PRD section headings** are fixed in `render_prd`, so the eval checklist
  tests the content rather than whether the model remembered a heading.
- **The 0.5 fit threshold** is a constant in `graph/nodes.py`.

### Model configuration

Three implementations sit behind one protocol in `graph/llm.py`, and every node
asks for a typed Pydantic model back, so a provider only has to map that onto
its own structured-output call.

| `LLM_PROVIDER` | Uses |
| --- | --- |
| `auto` (default) | Anthropic if `ANTHROPIC_API_KEY` is set, else OpenAI if `OPENAI_API_KEY` is set, else the stub |
| `anthropic` | `client.messages.parse`, adaptive thinking |
| `openai` | `client.responses.parse` with a strict JSON schema |
| `stub` | Deterministic, offline, no credentials |

`LLM_MODEL` must match the provider — a `claude-*` model for Anthropic, a
`gpt-*`/`o*` model for OpenAI. The startup check refuses a mismatch, and warns
loudly if the provider resolves to `stub`, because that quietly turns every PRD
into a fixture.

The stub derives its fixtures from the transcript with simple heuristics —
enough to differentiate the five eval scenarios — so `python -m evals.run` works
on a fresh clone with no credentials.

## Evals — the acceptance gate

```bash
uv run python -m evals.run           # all five scenarios, PRDs printed
uv run python -m evals.run --quiet   # checklist only
```

### Testing the payment gate

```bash
uv run python -m evals.test_gate
```

Runs unpaid → taster → quota exhausted → checkout → signed webhook → full call
against a real database. Paddle is faked at the network boundary and the
pipeline runs on the offline stub, so no live keys are needed, but the gate, the
Paddle signature verification (including replay rejection), and every database
write are real.

### Replaying a transcript

Proves the whole seam behind the call: transcript → pipeline → Postgres → alert
→ client pack.

```bash
docker run -d --name dta-pg -e POSTGRES_PASSWORD=postgres \
  -e POSTGRES_DB=digital_twin -p 55432:5432 postgres:16-alpine
# DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:55432/digital_twin
uv run alembic upgrade head

uv run python -m evals.replay              # good fit
uv run python -m evals.replay bad_fit      # the decline branch
```

It builds the payload a finished call would have stored, records the interview,
runs the pipeline in-process and prints every row that landed — including the
ten pack documents. Each run takes a fresh `conversation_id`, so it repeats
cleanly. These are real model calls, so give it a minute.

Exits non-zero if any check fails. Prompts are read fresh from `/prompts` on
every run, so the loop after a prompt edit is just: edit, re-run, compare. See
`evals/README.md` for the scenarios and what each check covers.

## Tracing

Langfuse wraps each run as one trace with a span per node. Set
`LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` to switch it on; with no keys
every tracing call is a no-op and the pipeline is unchanged. Telemetry failures
are logged and swallowed — they never break a run.

## Migrations

```bash
createdb digital_twin          # or point DATABASE_URL at an existing one
uv run alembic upgrade head
```

Alembic reads `DATABASE_URL` from your settings, not from `alembic.ini`.

## MCP servers

Each runs standalone over stdio:

```bash
uv run python -m mcp_servers.portfolio   # search_case_studies, list_case_studies, rate_card
uv run python -m mcp_servers.crm         # get_lead, list_leads, get_lead_history
uv run python -m mcp_servers.notify      # send_handoff_tool
```

`portfolio` reads `data/`, `crm` reads the same Postgres the API writes to, and
`notify` delivers the operator alert. The pipeline calls the same code in
process through `graph/tools.py` rather than over stdio — a background task
should not spawn a subprocess per node — but both paths go through
`mcp_servers/store.py`, so an external MCP client and the pipeline can never
quote different numbers.

### The numbers behind the prices

`data/rate_card.json` owns the price arithmetic: `low = effort.low_days ×
day_rate_low`, `high = effort.high_days × day_rate_high × (1 + contingency)`,
floored at `minimum_engagement`. `data/case_studies.json` holds the past work
the PRD cites by name.

Both ship with samples and both carry a `"reviewed": false` flag. While that is
false the startup check warns that every price quoted is fictional — set it to
`true` once the figures are yours.

## Operator review

The pipeline writes a proposal and sends an alert; `/operator/*` is where the
approve/reject actually happens.

```bash
TOKEN=$OPERATOR_TOKEN
curl -H "Authorization: Bearer $TOKEN" localhost:8000/operator/proposals
curl -H "Authorization: Bearer $TOKEN" localhost:8000/operator/proposals/$ID
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
     -d '{"decision":"approved","note":"Booked for the 14th."}' \
     localhost:8000/operator/proposals/$ID/decision
```

The pipeline's verdict (`decision`) and the human's (`operator_decision`) are
separate columns, because the operator overriding the model is the entire point
of the handoff.

The alert goes to `OPERATOR_WEBHOOK_URL` (any endpoint taking a JSON POST — a
Slack or Discord incoming webhook is quickest), or WhatsApp Cloud API if
`WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID` and `WHATSAPP_RECIPIENT` are all
set. With none configured it is logged. Delivery is best-effort by design: the
proposal is committed before any alert is attempted, so a failed notification is
an inconvenience and `/operator/proposals` is the durable queue.

## When things go wrong

Background work runs in-process. A crash or a redeploy between the call ending
and the end of the pipeline would strand the interview — nothing re-delivers a
finished call, and the lead is not going to hold it again.

Two recoveries close that:

- **On boot**, interviews with a transcript but no proposal are re-queued and
  run, in a background thread so startup is not blocked, under a Postgres
  advisory lock so multiple workers and replicas cannot process the same
  interview twice. Disable with `RECOVER_STALLED_ON_STARTUP=false`.
- **On demand**, `POST /operator/interviews/{id}/reprocess` re-runs the pipeline
  over a stored transcript, replacing any existing proposal. Also the way to
  re-run after editing a prompt.

`GET /operator/interviews/stalled` lists anything that fell through.

## Rate limits

`POST /voice/session` books a billable call, `POST /checkout` calls the Paddle
API, and `POST /verify/request` sends mail to an address somebody else typed.
The taster quota binds to an email address, and an address is claimed rather
than verified, so all three are rate limited per client IP per hour
(`RATE_LIMIT_CONVERSATION_PER_HOUR`, `RATE_LIMIT_CHECKOUT_PER_HOUR`,
`RATE_LIMIT_VERIFY_PER_HOUR`; `0` disables).

Counters are rows in Postgres, shared by every worker and replica. A fixed
window rather than a sliding one: one row per caller per window and a single
atomic increment, against a row per request and a scan per check. The trade is
that a caller can spend the allowance at the end of one window and again at the
start of the next.

If the database is unreachable the request is **allowed**. A limiter that fails
closed turns a database blip into a total outage, and these limits exist to
bound cost — the entry gate and the signed tokens are the security boundary.

**`FORWARDED_ALLOW_IPS` is part of this.** Callers are identified by
`X-Forwarded-For`, and uvicorn accepts that header from any peer it is told to
trust. Set to a wildcard, a client can vary the header and mint a fresh
allowance per request. The Dockerfile defaults it to the Docker bridge gateway;
point it at your load balancer.

## Running more than one worker

The Dockerfile runs two (`WEB_CONCURRENCY`). Two pieces of state have to be
shared for that to be correct, and both are in Postgres:

| State | Where | Why it cannot be process memory |
| --- | --- | --- |
| One live call per interview | `call_claims`, `app/services/callclaim.py` | Each worker held its own set, so one ticket opened one call per worker and every one of them billed |
| Rate limit counters | `rate_limit_windows`, `app/services/ratelimit.py` | The effective allowance was the configured number times the worker count |

The call claim is the more interesting of the two, because what it guards lasts
up to 45 minutes and the guard has to survive the holder being killed. The
holder refreshes a heartbeat every 20s; a claim silent for 75s is treated as
abandoned and can be taken over. So a crashed worker costs one heartbeat
interval rather than locking the interview away, and a worker that stalls long
enough to lose its claim is refused when it tries to refresh — two relays on one
interview is exactly what this prevents.

Anything added later that guards a limit with a module-level `dict` or `set`
will be wrong here in the same way. `mcp_servers/store.py` and the memoised LLM
client in `graph/nodes.py` are per-process *read* caches, which is fine.

## Docker

```bash
docker build -t digital-twin-agent .
docker run --rm -p 8000:8000 --env-file .env digital-twin-agent
```

The image runs as a non-root user, and the entrypoint applies `alembic upgrade
head` before starting the server. Set `RUN_MIGRATIONS=0` to run migrations as a
separate release step instead, which is the better shape once you have more than
a couple of replicas. Uvicorn runs with `--proxy-headers`, so put it behind a
TLS-terminating proxy — and set `FORWARDED_ALLOW_IPS` to that proxy's address
rather than leaving it wide, because that header is what rate limiting counts.

`WEB_CONCURRENCY` sets the worker count. See "Running more than one worker"
above for what makes that safe.

Point your load balancer's readiness check at `/ready` and its liveness check at
`/health` — the latter deliberately never touches Postgres, so a database blip
cannot make the platform kill a healthy container.

## Configuration

All settings come from the environment (or `.env`) via `pydantic-settings`; see
`app/config.py`. `.env.example` lists every key.
