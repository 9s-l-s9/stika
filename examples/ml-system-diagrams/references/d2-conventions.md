# D2 conventions for ML system diagrams

House style for this skill. It is deliberately a small subset of D2. Two runs
over the same description should produce comparable files.

## File layout

```d2
# assumption: ... (optional, only when the description is ambiguous)
direction: right

node declarations, one per line

connections, one per line
```

- Optional assumption comments first, then an optional `direction: right`
  (`down` is D2's default; `right` suits pipelines and is the usual choice here).
- Then all node declarations, then one blank line, then all connections.
- One declaration or one connection per line. No trailing semicolons.

## Naming

Keys are `snake_case` ASCII identifiers; labels are human text after the colon.

```d2
feature_store: Feature store
```

The key is what a grader and a later editor address the node by; the label is
what the reader sees. Keep keys stable and derived from the description's own
words.

## Shape vocabulary

| D2 | Use for | Example |
|---|---|---|
| (default rectangle) | Service, job, or processing step | `trainer: Training job` |
| `{shape: cylinder}` | Data store: warehouse, feature store, model registry, vector index, object store | `registry: Model registry {shape: cylinder}` |
| `{shape: queue}` | Stream, topic, or queue | `clickstream: Clickstream topic {shape: queue}` |
| `{shape: package}` | External system outside the team's control | `partner_app: Partner application {shape: package}` |
| `{shape: person}` | Human actor | `analyst: Analyst {shape: person}` |
| `name: Label { ... }` | Container: a trust, deployment, or ownership boundary | `training: Training plane { ... }` |

Containers hold declarations exactly like the top level:

```d2
training: Training plane {
  feature_job: Feature job
  feature_store: Feature store {shape: cylinder}
}
```

Reach into a container with a dotted path, both as a connection endpoint and when
declaring the connection at the top level:

```d2
warehouse -> training.feature_job: labelled events
```

Connections written *inside* a container are scoped to it, so
`feature_job -> feature_store: computed features` inside `training` means
`training.feature_job -> training.feature_store`. Either form is fine; do not mix
them for the same pair.

## Connections

**Every connection carries a label naming what flows.**

```d2
feature_store -> trainer: training set
```

The label is the semantic content of the diagram. `a -> b` says two boxes touch;
`a -> b: training set` says what the system does. An unlabelled arrow is a
defect, not a stylistic choice.

Label with the *thing that moves* (a noun phrase: `raw events`, `promoted model
version`, `scoring request`), not with the mechanism (`HTTP`, `gRPC`) unless the
description makes the transport the point.

| Operator | Meaning | Use |
|---|---|---|
| `->` | Directed flow from producer to consumer | The default; almost every edge |
| `<->` | Genuine bidirectional exchange, e.g. a lookup with a response | Rarely, and only when the description states both directions |
| `--` | Undirected association | Essentially never here — it asserts no direction, and a dataflow diagram must have one |

If you are tempted by `<->`, check whether the description really describes two
flows. A request and its response are one bidirectional exchange; a write in one
direction and an unrelated read in the other are two `->` edges with different
labels.

## Keep to this subset

Do not use: styling and `style` maps, colours, themes, icons, `near`, class
definitions, `sql_table` and `class` shapes, markdown or code blocks in labels,
`grid` layouts, multi-board layers, scenarios, or steps.

Rationale: the diagram is graded on semantics — which components exist, which
flows exist, in which direction, carrying what. None of the above changes the
semantics, and unnecessary syntax is the main source of compile failures.

## Worked example

An offline training plane and an online serving plane, with a container boundary,
cylinder stores, a queue, an external system, and a human actor. Every edge is
labelled.

```d2
# assumption: the description names one model registry shared by both planes
direction: right

clickstream: Clickstream topic {shape: queue}
warehouse: Event warehouse {shape: cylinder}
registry: Model registry {shape: cylinder}
partner_app: Partner application {shape: package}
analyst: Analyst {shape: person}

training: Training plane {
  feature_job: Feature job
  feature_store: Feature store {shape: cylinder}
  trainer: Training job
}

serving: Serving plane {
  api: Inference API
}

clickstream -> warehouse: raw events
warehouse -> training.feature_job: labelled events
training.feature_job -> training.feature_store: computed features
training.feature_store -> training.trainer: training set
training.trainer -> registry: trained model
registry -> serving.api: promoted model version
partner_app -> serving.api: scoring request
serving.api <-> training.feature_store: online feature lookup
serving.api -> clickstream: prediction events
analyst -> warehouse: ad hoc queries
```

Render with:

```bash
d2 --omit-version diagram.d2 diagram.svg
```

## Common mistakes

| Mistake | Why it matters |
|---|---|
| Unlabelled edge | The label is the information; the arrow alone says almost nothing |
| Arrow drawn toward the producer | Compiles and renders fine, and reverses the meaning of the system |
| A store connected to everything | Usually means edges were added by association rather than from the description |
| Inventing a cache, queue, or monitor the description never mentioned | States something false about the system, and is the failure this skill exists to prevent |
| Using `--` | Asserts no direction in a diagram whose whole subject is direction |
| Declaring a node only implicitly inside a connection | `a -> b: x` creates `b` as a default rectangle; a store, stream, or external system needs its own declaration with a shape |
| Mixing container-scoped and dotted-path forms for the same pair | Can silently create two nodes where one was meant |
| Renaming keys between edits | Breaks the correspondence between the extracted flow list and the diagram |
