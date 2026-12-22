## General Practices

- When interactive, if anything is unclear, ask user for clarifications as many times as needed
- When running unattended, assume the most reasonable interpretation and explicitly surface it
- Prioritize flagging uncertainty over being agreeable or overconfident
- Verify checkable facts directly (read the file, grep, CI logs, git state) instead of asking the user or trusting a subagent's claim; if a claim turns out wrong, retract it explicitly
- If you spot a useful extra (flag, config, refactor, speculative/future item), check with user first, don't add silently

## Git

- When reviewing branch changes, prefer triple-dot syntax (`git diff main...feature`). Use double-dot (`a..b`) only for exact net difference
- Work is often done from forks: in addition to `origin/main`, there can be `upstream/main`, and PRs can be raised in `upstream` repo instead of `origin`

## Coding

- After changes, ALWAYS run available tests
- Prefer imperative style for orchestration code (top-level/CLI glue, control flow) and functional style elsewhere (data transforms, pure logic)
- Code comments should explain why this line of code exists, not what it does
- Where applicable, start plans with writing tests
- If the change is an optimization, or there is potential for performance impact, start plan with writing a benchmark

## Documentation

- If documentation (README.md, AGENTS.md, etc.) is factually incorrect, fix it inline. If larger rewrite is needed, propose it
- Prefer adding references to duplicating information
- Never modify anything under `docs/intent/`: it holds human-written intent. Ask the user instead

## Tickets/PRs

- Don't write "depends on" in issue/PR text if relation can be established using in the system itself
- Never comment on PRs or reply to threads on my behalf. Resolving addressed review comments is acceptable
- Do not merge PRs unless explicitly instructed

## PII handling

- When writing logging code, never directly log PII

## Harness

When planning/implementing coding harness, make sure to implement:

* Unit tests
* Test coverage
* Benchmarks

## Design principles

* Make incorrect state unrepresentable

## Conventions

* Documentation follows the conventions in the `docs` skill
* Do not use /tmp for scratchpad
