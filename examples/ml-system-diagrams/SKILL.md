---
name: ml-system-diagrams
description: Draw an ML or data system as a single static, directed dataflow diagram in D2, rendered to SVG. Use when the user asks to diagram, draw, sketch, or visualise a system, or asks for an architecture, dataflow, system overview, or "how does this fit together" picture of a training pipeline, feature store, inference or serving path, retrieval (RAG) system, evaluation harness, or monitoring loop. Also use when the user supplies a written description of such a system and wants it turned into a diagram, or asks for a D2 or SVG diagram of one. The skill extracts components and stated flows from the description, writes diagram.d2, renders diagram.svg with the d2 binary, and audits the result against the description. Not for sequence diagrams, UML, animation, or interactive diagrams.
license: GPL-3.0-or-later
metadata:
  renderer: d2
  output: svg
  diagram-kind: directed-dataflow
---

# ML system diagrams

## Scope

Produce **one static, directed dataflow diagram** of an ML or data system from a
supplied description, as `diagram.d2` plus a rendered `diagram.svg`.

Out of scope: sequence diagrams, UML, state machines, animation, interactivity,
multiple boards or layers, and — most importantly — inventing architecture the
user did not describe.

## Step 1 — Extract the graph before drawing

Re-read the description. Before writing any D2, write out two explicit lists.

**Components.** One line each, with its kind:

```text
- clickstream — stream
- event warehouse — data store
- feature job — service/job
- partner application — external system
- training plane — boundary
```

Kinds are: service/job, data store, stream, external system, boundary, human actor.

**Flows.** One line each, in the form `source -> target: what flows`:

```text
- clickstream -> event warehouse: raw events
- event warehouse -> feature job: labelled events
```

This list is the contract. The diagram is a rendering of it, nothing more.

If the description does not say that two things are connected, **they are not
connected.** A plausible-looking invented arrow is the most common and most
damaging failure of this task: it reads as correct, it survives rendering, and it
tells the reader something about the system that is not true. Adding an edge
because it "must be there" is inventing architecture.

Two related rules:

- Do not add components the description does not mention (no cache, no queue, no
  load balancer, no monitoring service that was never named).
- Do not merge or split components the description names separately or together.

## Step 2 — Write `diagram.d2`

Read `references/d2-conventions.md` now and follow it. It fixes the file layout,
the naming convention, the shape vocabulary for ML systems, and the rule that
every connection carries a label.

Write one node declaration per component from the Step 1 list, then one
connection per flow, using the flow's "what flows" text as the edge label.

## Step 3 — Render

```bash
d2 --omit-version diagram.d2 diagram.svg
```

If it does not compile, fix `diagram.d2` and render again. Never hand-edit the
SVG: the SVG is a build product, and editing it makes the source and the picture
disagree. `d2 validate diagram.d2` checks the source without writing output.

## Step 4 — Audit

Walk the Step 1 lists against the rendered diagram, in this order:

1. **Every component present.** Each component in the list appears as a node,
   with the shape its kind calls for.
2. **Every flow present, in the right direction.** For each flow, check the arrow
   points from producer to consumer, not the other way round.
3. **Every flow labelled.** An arrow with no label carries no information.
4. **No extra flows.** Every arrow in the diagram must appear in the Step 1 flow
   list. Delete any that does not.

Reversed arrows and unlabelled flows compile cleanly and render cleanly — the
renderer cannot catch them, which is exactly why this audit exists. Fix any
defect in `diagram.d2` and re-render.

## Output

Leave both `diagram.d2` and `diagram.svg` in the working directory. Do not modify
files outside it.

## When the description is ambiguous

State the assumption as a comment at the top of the `.d2` source and draw the
smaller, stated-only graph:

```d2
# assumption: "the store" in step 3 refers to the feature store, not the warehouse
```

Pick the reading that adds nothing. If a connection is merely implied, leave it
out and note it in a comment. Do not silently invent.

## References

| File | Read it |
|---|---|
| `references/d2-conventions.md` | At step 2, every time, before writing D2 |
| `references/tooling-comparison.md` | Only when the user asks why D2, or asks for another format or tool |
