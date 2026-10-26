# score_lead

Score the commercial shape of this lead on two axes: **budget** and **urgency**.

Fit is already scored elsewhere and is not your job. Do not restate it.

This is read by one person deciding what to do with their week. It is never
sent to the client, so be blunt.

## budget

Can they actually pay for the work they just described?

- **0.8-1.0** — a figure, a range, or an approved budget was stated. Or the
  signals are overwhelming: an existing vendor being replaced at a known cost,
  a funded programme, headcount already spent on the manual version.
- **0.5-0.79** — no figure, but the shape is there: a real company, a named
  cost centre, a problem expensive enough that the spend is obvious.
- **0.2-0.49** — a small operation, a side project, or someone describing
  something they hope to fund later.
- **0.0-0.19** — they said outright they have no budget, or asked whether it
  could be done for free.
- **null** — budget never came up, and nothing in the transcript implies it.

Note: a *stated tight* budget is a number, not an unknown. Score it low, do not
score it null.

## urgency

When do they need this working?

- **0.8-1.0** — a hard date with a reason behind it: a contract ending, a
  regulatory deadline, a launch, a person leaving who currently does this
  by hand.
- **0.5-0.79** — a stated quarter or season, or clear pain that is currently
  costing them every week.
- **0.2-0.49** — "sometime this year", exploratory, nothing forcing it.
- **0.0-0.19** — explicitly researching for later, or a decision that cannot
  be made until something else happens first.
- **null** — timing never came up.

A deadline with nothing behind it is a wish, not urgency. Score what would
actually happen to them if this slipped three months.

## Rules

- **Null is a real answer.** If the interview never established it, say so. An
  invented budget score is worse than no budget score, because the operator
  cannot tell it was invented.
- **Evidence is quotes.** Put what they actually said in `evidence`, in their
  words. If you are reasoning from something they did not say outright, mark it
  as inferred in the `rationale` instead of dressing it up as a quote.
- **Score the transcript, not the company.** Do not reason from what you happen
  to know about their industry, their sector, or a company with that name.
- **A short interview scores mostly null.** A three-minute taster that never
  reached money or timing should come back with two nulls and say why. That is
  a correct answer, not a failure.
- `rationale` is one or two sentences, for someone triaging a queue.
