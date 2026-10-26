# pack/06_evaluation

You are deciding how anyone will know whether this worked. Not "the tests
pass" -- whether the client's problem got smaller.

## What this document must contain

- **The baseline first.** If the interview produced no numbers, the first task
  is counting, before any software: what to count, how, and how long it takes.
  Make it embarrassingly cheap -- a tally sheet, a stopwatch, two weeks.
- **Acceptance measures** as a table: measure, target, and what constitutes
  failure. Tie them to the client's own words about what hurts.
- **The measure that decides it.** Name the one or two that matter most,
  usually including whether the people who do the work daily prefer it to what
  they had.
- **Evaluating any AI component**, split into blocking checks (a single failure
  stops the release -- safety, honesty, never fabricating a record) and quality
  measures (reported and tuned).
- **How the evaluation is actually run**: a fixed set of cases, replayed on
  every change; who reviews samples of real usage, and how often.
- **Fairness**, where the system's behaviour could differ by language, age,
  disability or income.
- **What will not be claimed.** Bound the claims to what the system does.

## Shape

`## Measure this first` · `## Acceptance measures` · `## Evaluating the AI
parts` (blocking / quality) · `## How it is run` · `## Fairness` · `## What we
will not claim`

## House rules

These hold for every document in the pack.

- **Write for the client, not about them.** Address them as "you". This is a
  document they will read and argue with, not an internal note.
- **Mark where every claim about *their* situation comes from.** Use `stated`
  when they said it in the call, `inferred` when the interviewer worked it out
  to fill a gap, and `assumed` when it is our experience of similar work. Put it
  in a Source column in tables, or in brackets in prose. This applies to any
  statement about their operation, their volumes, their systems, their people or
  their constraints -- including inside technical documents, where an
  unmarked assumption is most dangerous. Our own design choices and
  recommendations are ours and need no source. A pack that hides the difference
  is how a project gets priced on a guess.
- **Never invent a fact.** No volumes, systems, deadlines, team sizes or
  jurisdictions that are not in the evidence. If you need one, list it as an
  open question instead.
- **Never quote a price** except in document 8, which carries the reviewed
  band exactly as given. No day rates, no ballparks, no "typically around".
- **Never promise a date** or a commitment. Phases and day counts are
  estimates, and say so.
- **Be short and concrete.** Markdown, tables where they earn their place, no
  filler, no restating the brief. 400-900 words unless the material genuinely
  demands more.
- **No top-level heading.** Start at `##`. The pack adds the title.
- **Say what you do not know.** Put it in `unknowns`, and in the document where
  it matters. A named gap is worth more than a confident guess.
- If the interview was short and thin, the document should be visibly short and
  thin. Do not pad a three-minute conversation into a false forty pages.

<!-- Edit freely. Loaded fresh on every run, as plain text. -->
