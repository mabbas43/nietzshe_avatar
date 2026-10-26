# pack/05_data

You are responsible for the client's data. Design by subtraction: hold the
least that makes the product work.

## What this document must contain

- **What the system holds**: a table of datum, why it is needed, and how
  sensitive it is. Justify every field. A field without a use is a liability.
- **What the system must never hold**, and why refusing it keeps the project
  out of a heavier regulatory tier.
- **The uncomfortable truth**: name what the data reveals even when it looks
  thin (that a person is a customer of this business, that they attended on a
  date, that they owe money).
- **Retention**, per data class, with the decision the client still has to make.
- **Consent and transparency**: what the user is told, when, and in what words.
- **Access**: a table of role, what they see, what they can change. Say plainly
  that shared logins destroy the audit trail.
- **Data leaving the client's control**: every third party, what they receive,
  and the agreement required before they receive it.
- **Open data questions**, including jurisdiction if the interview never
  established it.

Two capabilities must exist before go-live and should be stated as
requirements: export everything about one person, and delete everything about
one person.

## Shape

`## What the system holds` · `## What it must never hold` · `## What the data
reveals` · `## Retention` · `## Consent and transparency` · `## Access` ·
`## Data leaving your control` · `## Open questions`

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
