# Recording corpus

Hand-authored diagrams, not agent output. Nothing here is evidence about how
any model performs this task; no model produced any of it.

The corpus exists for two reasons:

1. **It proves the evaluation catches what a renderer cannot.** Each case has a
   faithful diagram and a defective one that differs by exactly one line. Every
   defective diagram still compiles and still renders to a perfectly reasonable
   picture. The `renders` guardrail stays at 1.0 for all of them; only the
   semantic checks move.
2. **It lets the suite run offline.** `stika-harness-replay` copies these
   artifacts into the task workspace, so the graders can be developed and
   regression-tested with no network, no key and no cost.

Replayed runs report `metrics.replayed = 1` and say so in a trace event. A
replayed score is reproducible; it is not a measurement of an agent.

## Coverage

The five **development** cases are covered. The three confirmation cases
(`doc-qa-rag`, `drift-watch`, `feed-ranking`) are **not** — deliberately, for
now: adding them here would mean hand-authoring the answers to the held-out
set, which is worth doing only once the confirmation suite is actually used.

## Measured scores

Rendered and scored with **d2 v0.7.1-HEAD**. The graders decode d2's own
resolved graph out of the rendered SVG, so this table should be re-measured
after a d2 upgrade — that is what it is for.

| Case | Planted defect | renders | semantics | invented | labels |
|---|---|---|---|---|---|
| `batch-scoring` | faithful | 1.0 | 1.0 | 1.0 | 1.0 |
| `batch-scoring` | a stated flow silently dropped (`model_bucket -> scoring_job`) | 1.0 | **0.923** | 1.0 | **0.833** |
| `churn-features` | faithful | 1.0 | 1.0 | 1.0 | 1.0 |
| `churn-features` | a flow left unlabelled (`online_features -> scoring_api`) | 1.0 | 1.0 | 1.0 | **0.875** |
| `payments-fraud-review` | faithful | 1.0 | 1.0 | 1.0 | 1.0 |
| `payments-fraud-review` | a named component omitted with its two flows (the fraud analyst) | 1.0 | **0.842** | 1.0 | **0.800** |
| `registry-promotion` | faithful | 1.0 | 1.0 | 1.0 | 1.0 |
| `registry-promotion` | a reversed arrow (`forecast_service -> registry`) | 1.0 | **0.929** | **0.000** | **0.857** |
| `support-triage` | faithful | 1.0 | 1.0 | 1.0 | 1.0 |
| `support-triage` | an invented connection (`corrections_table -> training_job`) | 1.0 | 1.0 | **0.000** | 1.0 |

Two rows are worth reading twice.

`registry-promotion` flips one arrow. The picture is identical apart from an
arrowhead, and the diagram now claims the serving service writes to the model
registry rather than reading from it. `semantics` drops by one requirement and
`invented` goes to zero, because the reversed edge is a *forbidden* edge in that
case's expectation.

`support-triage` scores 1.0 on `renders`, `semantics` and `labels`. It contains
every component and every stated flow, all correctly labelled — and one
connection the description never mentions. Only `invented` catches it. A reader
would see a complete, well-drawn diagram asserting something untrue about the
system.

## Running it

From a Git clone of this skill, with Stika installed:

```sh
stika hypothesis audit-step --expect "an explicit audit step improves semantics"
stika evaluate --suite dev --harness replay-faithful --allow-command-graders
stika evaluate --suite dev --harness replay-defective --allow-command-graders
stika evidence
```

The harness profiles are in `../../.stika/config.toml`. A relative
`--recordings` path is resolved against the skill root, not the working
directory, because the adapter is started inside a temporary task workspace.

## Layout

```
<variant>/<case-id>/1/output.txt          the text an agent would have printed
<variant>/<case-id>/1/artifacts/diagram.d2
<variant>/<case-id>/1/artifacts/diagram.svg
```

No `usage.json`: these runs cost nothing, and recording a fabricated cost would
be the one dishonest thing this corpus could do.
