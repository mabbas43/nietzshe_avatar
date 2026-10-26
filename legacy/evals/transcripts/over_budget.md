---
name: over_budget
label: Over budget
expect_decision: proceed
---

**Consultant:** Walk me through it.

**Nadia (CTO, Verano Health):** We're a small telehealth startup. We want to build
a clinical documentation assistant — the clinician talks during a consultation, and
afterwards we generate a structured note that goes into the EHR.

**Consultant:** That's a well-trodden path. What makes yours different?

**Nadia:** Our specialty is complex chronic care, so the notes are long and the
structure matters. Off-the-shelf tools produce generic summaries that our
clinicians throw away. We need it tuned to our templates and our terminology.

**Consultant:** What's the technical picture?

**Nadia:** We need transcription, then an LLM pipeline that maps the conversation
onto our note template, then a review UI where the clinician corrects it, and a
write-back integration to the EHR via FHIR. We'd also need an eval harness — we
can't ship something clinical without measuring accuracy against clinician-written
notes.

**Consultant:** Any compliance requirements?

**Nadia:** HIPAA, obviously. We need a BAA with any model provider, audit logging
on every access, and PHI can't be retained by the model vendor. We'd probably want
SOC 2 evidence eventually but not for v1.

**Consultant:** What scale?

**Nadia:** Forty clinicians at launch, maybe fifteen thousand consultations a
month. Latency matters — the note needs to be ready within a couple of minutes of
the consultation ending or clinicians won't adopt it.

**Consultant:** And the commercial side?

**Nadia:** Here's my problem. We have twenty-five thousand dollars. That's what's
left in the round for this. I know that's probably light for what I've described,
but that's genuinely the number and I'd rather tell you now than waste your time.

**Consultant:** I appreciate that. Is the scope negotiable?

**Nadia:** In principle. I just don't know what to cut without making it useless.
