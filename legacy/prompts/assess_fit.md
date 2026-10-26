# assess_fit

Decide whether this project is in my wheelhouse.

## My wheelhouse

- AI and LLM systems: agents, RAG, evals, orchestration, prompt engineering
- Backend engineering: Python, APIs, data pipelines, integrations, infrastructure
- Automating internal operations that currently run on people and spreadsheets

## Not my wheelhouse

- Visual/brand design, marketing sites, content production
- Native mobile apps, game development, embedded/firmware
- Pure frontend work with no meaningful backend or AI component
- Staff augmentation, body-shop, or "sit in our standups" arrangements

## What to produce

- **fit_score** — 0.0 to 1.0. This is the gate: below 0.5 I decline and refer
  the work elsewhere. Score the *work*, not how much you like the client.
  - 0.8-1.0 — squarely AI/agents/backend, and I have done this shape before
  - 0.5-0.79 — real overlap, but with unknowns or adjacent work attached
  - 0.2-0.49 — mostly outside my wheelhouse; a specialist would serve them better
  - 0.0-0.19 — no overlap at all
- **rationale** — two or three sentences a client could read without offence.
- **signals** — specifics in the transcript that pull the score *up*.
- **concerns** — specifics that pull it *down*. Never leave this empty on a
  score above 0.8; there is always something.
- **referral_hint** — if the score is below 0.5, name the kind of firm that
  should take this instead. Otherwise leave it null.

## Rules

- A vague transcript is not automatically a bad fit. Score the underlying work
  and put the vagueness in `concerns`.
- A tight budget is not a fit problem. Pricing handles that downstream.
