---
name: enterprise
label: Enterprise
expect_decision: proceed
---

**Consultant:** Thanks for setting this up. Who's on the call?

**Ellen (Director of Data Platform, Cantwell Assurance):** It's me, and Rajiv from
architecture, and Sofia from procurement will join for the last ten minutes.

**Consultant:** Understood. What's the problem?

**Ellen:** We're a general insurer, about eleven thousand staff. Our underwriters
work off a document pile — broker submissions, loss runs, surveys, schedules —
averaging around two hundred pages per submission. An underwriter spends most of a
day reading before they can quote. We want to compress that.

**Rajiv:** To be precise, we want structured extraction from the submission pack
into our rating engine's input schema, with confidence scores and provenance back
to the source page. Not a summary. Structured data.

**Consultant:** What volume?

**Ellen:** Around nine hundred submissions a week across three business units.

**Consultant:** What's the environment?

**Rajiv:** Azure, everything in our tenancy. We have an internal API gateway that
everything must route through. Models must be deployed in our subscription — we
won't call a public API endpoint. We have an existing Kubernetes platform and a
data lake we'd read from.

**Consultant:** Security and compliance?

**Rajiv:** We're regulated. You'd need to pass our third-party security review,
which takes about six weeks. Penetration test before production. All access via
SSO with our identity provider. Full audit trail, seven year retention. There's
also a model risk governance process — any model influencing an underwriting
decision goes through a validation committee that meets monthly.

**Ellen:** And we'd need it to integrate with our existing workflow tool, which is
a heavily customised ServiceNow instance.

**Consultant:** Who owns it after go-live?

**Ellen:** Our platform team, but they'd need to be trained and we'd want
documentation to our internal standard. We'd also expect you to work alongside two
of our engineers so knowledge transfers.

**Consultant:** What's the timeline and budget?

**Ellen:** We have budget approved for this financial year, in the low hundreds of
thousands. Timeline is driven by the security review more than the build. We'd
want a pilot on one business unit first, then a rollout decision.
