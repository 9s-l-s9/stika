# Example: `ml-system-diagrams`

A complete skill repository used to exercise Stika's contracts end to end. The
skill turns a written description of an ML system into a D2 dataflow diagram
rendered to SVG; the evaluation checks the *semantics* of what was drawn, not
whether a picture appeared.

This is the reference example for [PLAN.md](../../PLAN.md) Sprint 4. It exists
as much to test Stika as to be a useful skill: it is the first case that needs
task workspaces, produced artifacts, and graders that read files.

## What it contains

| Path | What it is |
|---|---|
| `SKILL.md` | The skill: extract the graph, write `diagram.d2`, render, audit |
| `references/d2-conventions.md` | The house D2 subset and the ML shape vocabulary |
| `references/tooling-comparison.md` | Why D2 rather than Mermaid, Graphviz, PlantUML or Structurizr — and when to switch |
| `evals/fixtures/<case>/system.md` | The system description handed to the agent, copied into its workspace |
| `evals/expected/<case>.json` | The semantic expectation: required nodes and flows, forbidden flows |
| `evals/recordings/` | Hand-authored diagrams used to regression-test the graders offline |
| `graders/d2graph.py` | Extracts the compiled graph from a rendered diagram |
| `graders/check_diagram.py` | The four checks Stika invokes |
| `.stika/evals/dev.yaml` | Development suite: five cases |
| `.stika/evals/confirm.yaml` | Confirmation suite: three held-out cases |

## The metric

`semantics` is the primary metric: the fraction of the case's required
components and required directed flows that the diagram actually contains.
Three guardrails run beside it:

| Grader | Checks | Kind |
|---|---|---|
| `renders` | the source compiles and renders | guardrail |
| `semantics` | required components and flows are present, with the right direction | **primary** |
| `invented` | no forbidden flow, and no more extra flows than the case allows | guardrail |
| `labels` | flows that must say what they carry, do | guardrail |
| `has_source` | `diagram.d2` exists and is not a stub | guardrail |

The suites gate on `renders == 1`, `invented == 1` and `invalid_rate <= 0`.
Gates are advisory: `stika conclude kept` reports them and asks, it does not
block.

### How the graders read a diagram

They do not parse D2. They render the diagram with `d2` and read **d2's own
resolved graph** back out of the SVG, where the compiler encodes each object
and connection key as base64 in a `class` attribute. Decoding those gives the
fully-qualified node keys, each connection's endpoints and connector
(`->`, `<->`, `--`), and the label text of both.

That matters for honesty: the grader compares against what the renderer
understood, not against what the agent typed. A source-text parser would
accept a typo that silently creates an extra node.

Node matching is deliberately tolerant — an expected `feature_store` matches a
node keyed `feature_store`, keyed `store.features` via an alias, or labelled
"Feature store" — so semantically equivalent diagrams score alike. Direction is
not tolerant: an arrow drawn the wrong way is wrong.

This is the one real coupling to a D2 implementation detail, and it is a
maintenance risk: pin the `d2` version and re-verify the recording corpus after
an upgrade. A grader that finds no decodable keys reports a tooling error rather
than scoring the diagram zero.

### Why this evaluation is worth running

A rendered diagram always looks right. Reversed arrows, dropped flows,
unlabelled edges and invented connections all compile, render, and read as
plausible architecture — which is exactly what makes them damaging. The
`evals/recordings/` corpus pairs each case with a diagram that renders perfectly
and is wrong in one specific way, and records the score each defect costs.

## Running it

The example is a skill repository, not part of Stika's package. Copy it
somewhere, make it a Git repository, and drive it with `stika`:

```bash
cp -r examples/ml-system-diagrams /tmp/ml-system-diagrams
cd /tmp/ml-system-diagrams
git init && git add . && git commit -m "ml-system-diagrams"
```

`.stika/config.toml` is already present, so `stika init` is not needed.

### Offline, with no model

The `replay` harness replays the hand-authored recordings, so the whole suite
runs with no network, no key and no cost. This is how the graders are developed
and how CI exercises the artifact path.

```bash
stika hypothesis audit-step --expect "an explicit audit step improves semantics"
stika evaluate --suite dev --harness replay-faithful --allow-command-graders
stika evidence
```

Every replayed run emits `metrics.replayed = 1`, and the adapter says so in its
trace: a replayed score is reproducible, but it is not a measurement of a model.

### With a real agent

```bash
stika evaluate --suite dev --harness claude --allow-command-graders
```

This runs the configured agent once per side, case and repetition — ten agent
runs for the five-case development suite — inside a fresh workspace seeded with
that case's `system.md`. Review `.stika/config.toml` before running it: it is
your account and your bill.

`--allow-command-graders` is required because the graders execute
`check_diagram.py` and `d2` on the host.

## Conventions worth copying into another skill

- **Expected results live outside the workspace.** `evals/expected/` is never
  copied into the agent's workspace; only `evals/fixtures/<case>/` is. The agent
  sees the task, never the marking scheme.
- **Graders resolve against `{root}`, the experiment root** — the same directory
  for baseline and candidate — so a hypothesis cannot change its own marking
  scheme halfway through a comparison.
- **One grader script, four checks.** `check_diagram.py --check <name>` keeps
  each metric separately reportable without four implementations of the same
  extraction.
- **A grader that cannot measure exits non-zero.** A missing `d2` or an
  unreadable expectation file is a measurement failure, which Stika excludes
  from the score and reports as `invalid_rate`. A diagram that will not compile
  is a *task* failure: score 0.0, exit 0. Getting this boundary right is what
  stops a broken toolchain from looking like a bad skill.

## Status

The skill, its eval sets and its graders are complete and verified offline
against the recording corpus. No behavioural study against a real agent has been
run yet, so nothing here is evidence about how well any model performs this
task. The hypotheses Sprint 4 calls for — graph extraction before rendering, and
a final direction and label audit — are stated in `SKILL.md` but have not been
tested as experiments.
