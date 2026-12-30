# ADR 002 · Fail closed on budget breaches

**Status** Accepted

## Context

A project can have budget left after its shared team cap is exhausted. Smaller models can preserve some throughput if enough budget remains.

## Decision

Check the combined input and output ceiling, then admit whole requests only if both monthly caps can cover their estimated cost. Deny by default. When the policy explicitly enables fallback, check a cheaper fast/mini route with the original token counts and a cache miss. Require both caps to permit that route. Complex traffic requires separate opt-in.

A fallback-enabled project can configure a soft threshold as a fraction of each governing cap. The next eligible request moves to fast/mini when its planned cost would push spend above the project or team threshold. A request can use the planned tier up to the threshold exactly. The default fraction of 1 preserves hard-cap-only fallback.

## Consequences

The simulator records denied and degraded volumes without charging denied requests. Budget summaries show which scope has available headroom. Deterministic cohort order exposes priority trade-offs. A production gateway needs atomic reservations across both scopes and reconciliation against actual usage.
