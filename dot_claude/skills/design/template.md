# Design doc template

A guide, not a mandate: drop sections that do not apply and split those that grow. Do not add a Goals or Non-goals heading, author, date, status, options matrix, task list or changelog.

```markdown
# <Topic noun>

Target state: <what is not built yet>. Today <what happens instead>.

<The outcome or rule in one or two sentences, before any mechanism.>

## <Behaviour, one section per topic, not per phase>

1. <Flow as numbered steps.>

| Case | Result |
| --- | --- |
| <contract or case> | <what happens> |

<Mermaid sequence diagram, only where several parties interact.>

## Failure cases

| Case | Result |
| --- | --- |
| <failure or race> | <what the system does, what the user sees> |

## Limits and configuration

| Setting | Default | Reason |
| --- | --- | --- |
| `<name>` | <value> | <why this number> |

## Observed behaviour

<Facts established by experiment that the design rests on.>

## Why <the choice>

<The reason, tied to a constraint or a fact above.>

## Why not <a rejected alternative>

<One short section per alternative.>

## Known limitations

- <Accepted limit or deferred work, and its consequence.>

## To verify before building

- <Unproven assumption, how to test it, and what changes if it is false.>
```

For a stateful system, also state its invariants and what holds after each failure.
