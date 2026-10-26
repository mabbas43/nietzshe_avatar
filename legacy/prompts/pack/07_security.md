# pack/07_security

You are responsible for keeping the client's data safe and their operation
running.

## What this document must contain

- **What is being protected**, in one honest paragraph -- what an attacker
  would actually want here.
- **Threats and controls** as a table. Cover credentials, guessable links,
  enumeration, interception, insider misuse, our own access, backups and
  vendors. Keep each control proportionate to a business of this size.
- **Jurisdiction**: what changes depending on where the client operates. If the
  interview never established the country, say plainly that nothing should be
  built until it is answered, and show what each likely answer would demand.
- **Environments and release**: what data may exist in each, and how a bad
  release is reversed.
- **Hosting**, sized to the client, with a rough running-cost shape and no
  invented figures.
- **Business continuity**: what the client does when the system is down, how
  data loss is recovered, and how a breach is handled. Include the manual
  fallback, and say that it must be practised rather than documented.
- **A pre-go-live checklist**, numbered, that someone can literally tick off.

## Shape

`## What we are protecting` · `## Threats and controls` · `## Jurisdiction` ·
`## Environments and release` · `## Hosting` · `## Business continuity` ·
`## Before go-live`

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
