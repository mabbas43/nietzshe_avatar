---
name: good_fit
label: Good fit
expect_decision: proceed
---

**Consultant:** Thanks for making the time. Tell me what's going wrong.

**Priya (Head of Ops, Kettlewell Logistics):** Our claims process is drowning us.
A customer files a damage claim by email, and then a human has to read it, find
the shipment in our TMS, pull the proof-of-delivery photos, decide whether it's
covered, and write back. We do about four hundred a month and it takes two people
full time.

**Consultant:** What does the email actually look like?

**Priya:** Unstructured. Sometimes a forwarded chain, sometimes a photo of a
handwritten note. There's no form. We've tried to make customers use a form and
they just don't.

**Consultant:** So what do you want built?

**Priya:** I want an agent that reads the inbound email, extracts the claim
details, looks up the shipment in our system, and drafts a decision with the
reasoning. A human still approves it — I'm not letting an AI pay out claims
unsupervised. But I want the human doing thirty seconds of review instead of
fifteen minutes of digging.

**Consultant:** What systems does it need to reach into?

**Priya:** Our TMS has a REST API, that's fine. The photos are in S3. And we'd
need it to write the decision back into the TMS as a note. We're a Python shop
already so nothing exotic please.

**Consultant:** Any constraints I should know about?

**Priya:** It has to be auditable — if a regulator asks why a claim was denied we
need the full reasoning trail. And it can't be slower than a few minutes per
claim. Data can't leave our AWS account, we're under contract on that.

**Consultant:** What about the ones it gets wrong?

**Priya:** That's why the human's there. But I'd want to know how often it's
wrong. Some kind of ongoing measurement, not just a demo that looks good once.

**Consultant:** What's the timeline?

**Priya:** We'd like something working in the next couple of months. Not a
prototype — something that actually handles real claims.
