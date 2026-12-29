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
| `render.yaml` | Render Blueprint: API, web, Postgres, secrets group |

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
`TTS_API_KEY` and `TTS_VOICE_ID` are set; the widget then says so.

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

## Deploy (Render)

`render.yaml` defines everything; CI is in `.github/workflows/ci.yml`. Steps that need your
accounts:

1. **Render**: New → Blueprint → this repo. Fill in the `intake-secrets` group (LLM, Deepgram,
   Cartesia, Resend keys, `NOTIFY_EMAIL`, `FROM_EMAIL`; `IP_HASH_SALT` is generated), and set
   `ALLOWED_ORIGINS` (API) and `NEXT_PUBLIC_API_URL` (web) to each other's public URLs.
   The API refuses to start in prod while any required setting is missing, and lists them.
2. **Resend**: verify the sending domain used in `FROM_EMAIL`.
3. **GitHub**: push to `main`; Render deploys only after CI passes (`autoDeployTrigger:
   checksPass`).
4. **Custom domain**: add it to both services in Render, update `ALLOWED_ORIGINS` and
   `NEXT_PUBLIC_API_URL`, then redeploy the web service (that variable is baked in at build).
5. **Spend limits**: set them on the LLM, Deepgram and Cartesia accounts before going live.

Region is `frankfurt` in the Blueprint; change it to the one closest to your visitors (voice
latency) before the first deploy.

### After deploying

- Have a real voice conversation from a phone over `wss://` and confirm the email arrives.
- Search the API logs for `voice call ... latency p50=` (target p50 < 1.5s, p95 < 2.5s).
- Interrupt the assistant mid-sentence; audio should stop within ~300ms.
