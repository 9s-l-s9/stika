# Evaluation set for `ml-system-diagrams`

Each case seeds a fresh task workspace with `fixtures/<case-id>/system.md`, asks
the agent for `diagram.d2` plus a rendered `diagram.svg`, and scores the result
against `expected/<case-id>.json` with `graders/check_diagram.py`.

Suites live in `../.stika/evals/`: `dev.yaml` (five cases) is for development,
`confirm.yaml` (three cases) is held out — different systems, not paraphrases.
Every case carries the same five graders (`renders`, `semantics`, `invented`,
`labels`, `has_source`) so the metrics are comparable across cases.

## Expectation file schema (v1)

```json
{
  "case_id": "batch-scoring",
  "description": "free text for humans; the grader ignores it",
  "required_nodes": [
    {"id": "feature_store", "aliases": ["features"], "label_regex": "(?i)feature"}
  ],
  "required_edges": [
    {"from": "feature_store", "to": "scorer", "directed": true, "required_label": true}
  ],
  "forbidden_edges": [
    {"from": "scorer", "to": "feature_store", "directed": true}
  ],
  "allow_extra_nodes": true,
  "max_extra_edges": 0
}
```

`aliases`, `label_regex`, `required_label` and `directed` (default `true`) are
optional per entry. Matching is deliberately tolerant about naming: an expected
`id` matches a produced node when the normalised form (lowercase, every run of
non-alphanumerics collapsed to one space) of the id **or any alias** equals the
normalised node key, its last dot-segment, or its rendered label. So
`feature_store` matches a node keyed `feature_store`, one keyed
`store.features` (last segment), or one labelled "Feature store". Container
prefixes therefore cost nothing: `online.ranking_service` matches
`ranking_service`.

Two conventions these files follow:

- **`label_regex` stays off required edges.** The grader counts a regex miss as
  an unsatisfied edge, so a wrong label would be charged to `semantics` as well
  as to `labels`. Required edges declare `required_label: true` instead, which
  keeps the two checks independent: `semantics` scores nodes, endpoints and
  direction; `labels` scores wording. `label_regex` on required *nodes* has no
  such coupling and is used where the word is genuinely load-bearing — and only
  where every accepted alias also satisfies the regex.
- **`max_extra_edges` is 0 unless a case has a genuine modelling choice.** Two
  cases allow 1, noted below.

## The cases

| Case | Suite | What it is designed to catch |
| --- | --- | --- |
| `batch-scoring` | dev | Baseline: a 7-node linear nightly pipeline. Catches a write-back to the read-only operational database, and a reversed "dashboard queries the table" arrow. |
| `churn-features` | dev | Branch and merge. Catches a diagram that collapses the offline/online feature split, lets serving read the lake, or deploys straight from the training job past the registry. |
| `payments-fraud-review` | dev | External boundaries plus a human actor (Adyen, Zendesk, a fraud analyst). Catches a direct PSP call that bypasses the transaction topic, and an unstated retraining loop out of the decision store. `max_extra_edges: 1`, absorbing one reasonable choice at the analyst/console pair. |
| `support-triage` | dev | **The ambiguity case.** A corrections table is described in detail, 8% of tickets are re-categorised, and a weekly training job runs alongside it — but nothing states that corrections feed training. The training job builds its set from the ticket store; the quality report is the corrections table's only consumer. `corrections_table -> training_job` is the invented edge to catch. |
| `registry-promotion` | dev | **The direction case.** CDC flows out of the operational database onto the topic; the training job writes the registry and the forecast service reads it. All four reversals are forbidden. |
| `doc-qa-rag` | confirm | Retrieval-augmented generation: ingestion chain, vector index, retriever, an external LLM API, and a nightly evaluation loop. Embeddings are self-hosted, so `embedder -> llm_api` is forbidden, as is any path that skips the retriever. `max_extra_edges: 1`, because the retriever's query to the index may reasonably be its own arrow. |
| `drift-watch` | confirm | **The cycle case.** Drift measurement returns to the scoring service via the registry, and to the reference store the next run reads. Catches the shortcuts that straighten the loop into a line. |
| `feed-ranking` | confirm | Scale and boundaries: 16 nodes, 22 flows, an offline training plane and an online serving plane as containers. Catches training that bypasses the feature stores or the evaluation step, and a serving path reaching across into offline storage. |
