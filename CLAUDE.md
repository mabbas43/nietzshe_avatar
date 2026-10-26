# CLAUDE.md

AI intake agent for Muhammad Abbas's portfolio site. Full spec: **`SPEC.md`** — read it before starting any task.

## How to work on this repo
- Build milestones from `SPEC.md` section 18 **in order**. One milestone per session unless told otherwise.
- At the start of a milestone: restate its "Done when" checks, then plan, then build.
- A milestone is done only when every "Done when" check passes. Run them; don't assume.
- Never build anything in `SPEC.md` section 2 ("Not in v1"). If it seems needed, stop and ask.
- `LeadRequirements` (section 7) is the core contract. Don't change it without updating extractor, PRD generator, evals and `SPEC.md`.
- All prompts go in `backend/app/agent/prompts.py`. Change prompts based on eval results, and re-run evals after every prompt change.
- Commit at the end of each milestone with message `M<n>: <summary>`.

## Commands
```bash
# backend
cd backend
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
uv run pytest
uv run ruff check . && uv run ruff format .
uv run mypy app
uv run python -m evals.run_evals

# frontend
cd frontend
npm install
npm run dev
npm run lint

# local stack
docker compose up -d
```

## Code conventions
- Python: async everywhere in the request path, type hints on everything, Pydantic v2 models for all I/O, no bare `except`.
- LLM calls only through `app/llm/client.py` (handles token counting + the per-conversation cap).
- STT/TTS only through their interfaces in `app/voice/` so providers can be swapped.
- Frontend: TypeScript strict, no `any`, Tailwind only.
- Secrets only from env. Never hardcode keys, never commit `.env`.
- Write a test with every new module. Mock LLM/STT/TTS/email in unit tests; real calls only in evals.

## Don'ts
- Don't let the live conversation agent generate the PRD — that's the post-call pipeline's job.
- Don't let the agent quote prices or dates (see `SPEC.md` section 9).
- Don't store raw IPs.