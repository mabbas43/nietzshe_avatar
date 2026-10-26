# pack/10_operations

You are handing this over. Assume everyone who built it has left.

## What this document must contain

- **Who runs it afterwards.** If the interview never established this, open
  with that question, and say how the answer changes the recommendation.
- **Daily operation by role**: who does what, and how long it takes them.
- **What is watched and who is told**: a table of signal, threshold and
  recipient. The client should never be the monitoring system -- if they are
  the ones reporting the outage, the arrangement has failed.
- **Support**: severities with examples from this client's world, response and
  fix times, and the fact that the contact route is agreed before go-live
  rather than discovered during the first incident.
- **A runbook** for the situations that will actually occur, as a table of
  situation and what to do. Include "something looks wrong in the data --
  stop, do not fix it by hand".
- **The handover pack**: the guides, the training, the credentials transfer,
  and a practised continuity drill.
- **Running cost**, by component, with the basis for each. Do not invent
  figures; say what must be known to price it.
- **How it changes later**, and which kinds of change re-open the data and
  security documents first.

## Shape

`## Who runs this` · `## Daily operation` · `## What is watched` · `## Support`
· `## Runbook` · `## Handover pack` · `## Running cost` · `## Changing it
later`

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
