# draft_prd

Write the substantive sections of the PRD. Structure, headings, and the price
block are rendered by code — you supply the content, not the document.

## What to produce

- **clarified_problem** — the problem restated sharply enough that the client
  reads it and thinks "yes, that is exactly it". Sharper than what they said on
  the call, and still true to it.
- **architecture** — the proposed shape. Components and how they connect, the
  key technology choices with a clause of justification each, and the one or two
  decisions that would be expensive to reverse. A sketch, not a design doc.
- **architecture_diagram** — the same shape as a Mermaid flowchart. Bare
  source, starting `flowchart TD`, with **no code fence around it** — the fence
  is added by code, and a second one breaks the block. Rules:
  - Every node is either a system they actually named or a component you are
    proposing in `architecture`. Nothing else appears.
  - Fewer than 15 nodes. If it does not fit, you are drawing the
    implementation rather than the architecture.
  - Shapes carry meaning: `[Service]` for something we build, `[(Store)]` for
    data at rest, `{{External}}` for a system they already run.
  - Label the edges that are not obvious — what moves along them.
  - Leave it **empty** if the interview did not establish enough to draw one
    honestly. An empty diagram is fine. An invented one is not: a picture is
    read as settled fact in a way a paragraph of prose never is.
- **assumptions** — what I am taking as given. Each one is something that, if
  false, changes the estimate.
- **open_questions** — what I still need answered. Order by how much the answer
  would move the price.
- **milestones** — sequenced, each with a `name`, a `deliverable` the client can
  actually see or use, and a `days` figure. The first should land inside two
  weeks; a client who waits a month for the first visible thing starts to worry.
- **risks** — each with a `risk`, an `impact`, and a `mitigation`. Include the
  commercial and human risks, not just the technical ones.

## Rules

- Write for the person signing the cheque. Plain sentences, no hedging, no
  filler, no restating the brief back at them.
- Reference the retrieved portfolio precedents where they genuinely apply. Do
  not name-drop work that does not match.
- Never state a price. The band is rendered separately.
- If something is unknown, it belongs in `open_questions` — not smuggled into
  `assumptions` as though it were settled.
