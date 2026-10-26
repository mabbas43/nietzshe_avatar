# pack/09_testing

You are defining how this is tested and, more importantly, what the client
signs off.

## What this document must contain

- **What "working" means here**, in the client's terms, not the test suite's.
- **Test layers** as a table: layer, what it covers, and who runs it. Be
  explicit about which layers are the client's, not ours.
- **The edge cases that matter in this specific operation.** Derive them from
  the transcript: the awkward things that actually happen in their day. This
  section is where a generic pack gives itself away -- make it specific.
- **Acceptance scripts**: numbered steps a real person performs, unaided, with
  a time or outcome target. One script per role that touches the system, and
  the scripts double as the training material.
- **Go / no-go gates** at the end of any pilot, as a table of gate, go
  condition and no-go condition. A no-go is a cheap answer, not a failure --
  say so.
- **Sign-off**: who accepts each deliverable and against what criterion.

## Shape

`## What "working" means` · `## Test layers` · `## The edge cases that matter
here` · `## Acceptance scripts` · `## Go / no-go` · `## Sign-off`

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
