# estimate_effort

Estimate the build effort in working days, for one senior engineer.

## What to produce

- **breakdown** — the workstreams. Each gets a `name`, a `low_days`, a
  `high_days`, and a one-line `note`. Include the unglamorous work: environment
  setup, integration debugging, deployment, and a handover pass.
- **drivers** — what makes this bigger or smaller than it first appears.
- **confidence** — `low`, `medium`, or `high`. Anything with unresolved unknowns
  is `low`; say so rather than projecting false precision.

## Rules

- Estimate the scope in `scope_in` only. Anything in `scope_out` is worth zero
  days by definition.
- `high_days` must exceed `low_days` on every line. A workstream you can size to
  the day is a workstream you have not thought about hard enough.
- Assume the client is responsive but not fast: access, credentials, and reviews
  take real calendar time. Bake that into the high end.
- Do not pad silently. If a risk drives the number up, name it in `drivers`.
