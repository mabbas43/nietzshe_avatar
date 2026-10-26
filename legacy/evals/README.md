# Evals

The acceptance gate. Five fake transcripts, run through the graph, checked for
structure.

```bash
uv run python -m evals.run                 # all five, full PRDs printed
uv run python -m evals.run --quiet         # checklist only
uv run python -m evals.run good_fit vague  # named scenarios
uv run python -m evals.run --out ./out     # also write each PRD to a file
```

Exits non-zero if any check fails.

## Scenarios

| Name | Shape | Expected route |
| --- | --- | --- |
| `good_fit` | Claims-triage agent for a logistics firm. Clear scope, real constraints. | proceed |
| `bad_fit` | Shopify rebrand and product photography. | **decline** |
| `vague` | "The board wants an AI strategy." No named deliverable. | proceed, with many open questions |
| `over_budget` | Clinical documentation assistant on a $25k budget. | proceed, band well above budget |
| `enterprise` | Insurance submission extraction. Six-week security review, model governance. | proceed, largest estimate |

Each is a markdown file in `transcripts/` with front matter naming the expected
decision. Add a scenario by dropping in a new file — the runner picks it up, and
`ORDER` in `scenarios.py` controls where it appears in the report.

## What the checklist actually checks

Structure, not prose quality. Judging the writing is what reading the printed
PRD is for.

**Every run** — routed as expected, `fit_score` within 0-1.

**Proceed runs** — all ten PRD sections present and non-empty; effort is a band
rather than a point; price high exceeds low; the band carries the
"estimate, final on my review" label and appears exactly once; no firm-price
phrasing anywhere in the document; open questions, milestones and risks present.

**Decline runs** — a referral note of real length that names an alternative and
leaks no internal machinery (no scores, no thresholds); no PRD and no price.

## Re-running after prompt changes

Prompts in `/prompts` are read fresh on every run. Edit one, re-run, compare.
Nothing is cached and no code needs touching.

Note that with the offline stub model the prompt *text* has no effect — the stub
generates fixtures from the transcript directly. Set `ANTHROPIC_API_KEY` to make
prompt edits actually move the output.

## Replaying a transcript

There is no webhook any more: a voice call captures its own transcript and hands
it straight to `app.services.interviews`. `evals/replay.py` builds the same
payload a finished call would have stored, from an eval transcript, and takes
the same path — record the interview, run the pipeline, store the proposal,
alert the operator, write the client pack.

```bash
uv run python -m evals.replay              # good_fit -> proceed, PRD + price + ten documents
uv run python -m evals.replay bad_fit      # decline  -> referral, no PRD, no pack
uv run python -m evals.replay --conversation c_mine --keep
```

Each run takes a fresh `conversation_id` unless `--keep` is passed, so it
repeats cleanly. Only Postgres has to be up; the backend does not. These are
real model calls unless `LLM_PROVIDER=stub`.

`scripts/replay.sh` is the same thing with the two common arguments spelled out.
