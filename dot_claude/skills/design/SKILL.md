---
name: design
description: Design or review systems, APIs, schemas and data structures. Assess feasibility, compare architectural alternatives and recommend simplifications. Use for design decisions, excluding routine implementation and code review.
---

# Design

Help the user choose a design that meets their constraints. Match the deliverable to the request, from a short comparison to a schema or design doc. Write schema files when requested. Implementation requires a separate request.

## Approach

Read `docs/intent/` first if present, then the relevant architecture docs and code. Raise conflicts with intent before treating the design as settled. Never edit `docs/intent/`.

- Establish the current state, desired outcome and hard constraints. Verify facts the recommendation relies on and label unverified assumptions.
- Check existing platform, library and repository capabilities before proposing custom machinery. Compare viable alternatives against the same constraints, including keeping the current approach when reasonable.
- Recommend an option with its trade-offs. Explain every added component and consequential limit. Distinguish accepted limitations from unmet requirements.
- Identify assumptions that could change the recommendation and how to test them. Describe scenarios or measurements that would verify the design. For large changes, outline a useful first increment.
- Put consequential unresolved choices to the user as numbered options with context and a recommendation. Keep optional features separate and make departures from the user's proposal explicit. Do not add features, weaken guarantees or settle open questions silently.

For reviews, lead with the most consequential findings, explaining the failure or cost and a concrete improvement. Look for components and responsibilities that can be removed.

## Design principles

- Prefer the simplest mechanism that meets the requirements. Address structural causes and justify abstractions through expected variants. Require compatibility only for actual consumers or contracts.
- Give authoritative data and decisions a clear owner. Make incorrect states unrepresentable. Give each variant only its valid fields, split compound identifiers into typed fields and constrain relationships to valid targets. Use names from the user's domain.
- Follow state through concurrency, retries, crashes and dependency failures. State what remains true, what the user sees and how recovery works. Bound retries and resource use, and make repeated operations safe.
- Check the intended scale and runtime limits. Store durable or shared state outside individual processes. Avoid idle cost where practical and compare running costs against the user's budget.
- Design access around required permissions and data boundaries. Prefer keyless authentication where supported. Use stable provider identifiers for identity and treat email as mutable contact data.
- Weigh the consequence and likelihood of hazards against mitigation cost. Documenting an accepted risk is an option when requirements still hold.

## Design docs

When a document is requested, follow the `docs` skill and use [template.md](template.md) selectively. Update the topic under `docs/architecture/` and link it from `docs/README.md`. Present the design for approval with any unresolved decisions.
