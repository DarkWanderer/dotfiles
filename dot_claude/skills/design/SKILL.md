---
name: design
description: Use this skill when you need to design or review a system, API, or data structure. It is not for implementing the design. The design skill is for high-level planning and decision-making, not low-level coding.
user-invocable: true
disable-model-invocation: false
---

# Design

Produce or review a design. Implementation is out of scope.

1. Read `docs/intent/` first if it exists. It is the authority on purpose and non-goals. If the design conflicts with it, raise the conflict with the user instead of working around it.
2. Read the docs under `docs/architecture/` that cover the area, so the design extends them instead of repeating them.
3. Write the design as a doc under `docs/architecture/`, following the `docs` skill: one topic per file, current or labelled target state only, linked from `docs/README.md`. Edit the existing doc when the topic already has one.
4. Record rationale as "Why" and "Why not X" sections in that doc. Do not create ADR files.
5. Never write under `docs/intent/`. If the design needs a different intent, tell the user.
6. Keep discussion in the bead or PR, not in the doc.
