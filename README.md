# Intake Agent

A voice + text AI assistant for Muhammad Abbas's portfolio site. It talks to potential
clients, collects their project requirements, and after the conversation ends emails Muhammad
a lead summary plus a draft PRD. The full spec is in [`SPEC.md`](SPEC.md).

```
Visitor ── text (REST + SSE) ──┐
        └─ voice (WebSocket) ──┴─► live agent (LangGraph, cheap model, guardrails)
                                        │ conversation ends
                                        ▼
                   post-call pipeline: extract → PRD → save → email (stronger model)
```

| Path | What lives there |
|---|---|
| `backend/app/agent/` | conversation graph, guardrails, prompts (all of them), lifecycle service |
| `backend/app/pipeline/` | extractor, PRD generator, email, pipeline orchestration |
| `backend/app/voice/` | WebSocket gateway, STT (Deepgram) / TTS (Cartesia) interfaces, barge-in VAD |
| `backend/app/maintenance.py` | recovers lost pipeline runs, closes abandoned conversations |
| `backend/evals/` | extraction/PRD evals and the simulated-visitor eval |
| `frontend/` | Next.js landing page + chat/voice widget |
| `render.yaml` | Render Blueprint: API and static site |

## Run it locally

Needs Docker, [uv](https://docs.astral.sh/uv/) and Node 22.

```bash
cp .env.example .env          # add at least GROQ_API_KEY (free)
docker compose up -d db       # Postgres on :5432

cd backend
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload            # API on :8000

cd ../frontend
cp .env.example .env.local    # NEXT_PUBLIC_API_URL=http://localhost:8000
npm install
npm run dev                   # site on :3000
```

The default models are free: Groq first, then Gemini if `GEMINI_API_KEY` is set. Free quotas are
small (Groq: 100 requests/day and 8K tokens/minute per model, and each visitor message uses two
requests), so the client moves to the next model in the list when one is rate limited. Google may
use free-tier Gemini content to improve its products, and conversations contain visitors' names
and emails, so leave that key empty if that's not acceptable.

Without Resend configured, dev writes each email (with its PRD and transcript attachments) to
`backend/outbox/` instead of sending it. Voice is switched off until `STT_API_KEY`,
`TTS_API_KEY` and `TTS_VOICE_ID` are set, and the widget hides it unless
`NEXT_PUBLIC_VOICE_ENABLED=true` in `frontend/.env.local`.

### Checks

```bash
cd backend
uv run pytest                                   # needs the db container
uv run ruff check . && uv run ruff format --check . && uv run mypy app
uv run python -m evals.run_evals                # extraction + PRD, real LLM calls
uv run python -m evals.simulate                 # simulated visitors vs the live agent
uv run python -m app.pipeline.run --fixture evals/fixtures/01_hot_lead_clear.json

cd ../frontend
npm run lint && npx tsc --noEmit && npm test && npm run build
```

Re-run both evals after any change to `backend/app/agent/prompts.py`.

## Deploy (free: Render + Neon)

`render.yaml` defines the API and the static site; CI is in `.github/workflows/ci.yml`.

1. **Neon** (https://neon.com): create a project in Frankfurt and copy its connection string.
2. **Groq** (https://console.groq.com/keys) and **Resend** (https://resend.com/api-keys): create
   an API key on each.
3. **Render**: New → Blueprint → this repo, `main` branch. Fill in `DATABASE_URL` (the Neon
   string, as is), `GROQ_API_KEY`, `RESEND_API_KEY` and `NOTIFY_EMAIL` (the address of your Resend
   account). The API refuses to start in prod while a required setting is missing, and lists them
   in its log. Migrations run each time it starts.
4. Check the URLs Render assigned. If a name was taken and Render added a suffix, update
   `ALLOWED_ORIGINS` and `NEXT_PUBLIC_API_URL` in `render.yaml` to match.

After that, every push to `main` deploys once CI passes.

What free costs you: the API sleeps after 15 idle minutes and takes about a minute to wake (the
site starts waking it on page load), and leads from abandoned chats are emailed only when the next
visitor wakes it. Don't keep it awake with a pinger: the API checks the database every 5 minutes,
which would use up Neon's free compute hours.

### Later

- **Custom domain**: add it to the site in Render, add its URL to `ALLOWED_ORIGINS`, and verify it
  in Resend so `FROM_EMAIL` can use it.
- **Voice**: set the API's plan to `starter`, add `STT_API_KEY`, `TTS_API_KEY` and `TTS_VOICE_ID`,
  and set `NEXT_PUBLIC_VOICE_ENABLED` to `"true"`. Search the API logs for
  `voice call ... latency p50=` (target p50 < 1.5s, p95 < 2.5s), and set spend limits on the
  Deepgram and Cartesia accounts.
