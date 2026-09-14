# Stika — One-Pager

## Core Question
**How can we systematically engineer, evaluate, and improve agent skills?**

## Approach: Hypothesis-Driven Skill Engineering
A skill is a small ML system: it solves a defined task and produces a defined
output (an artifact or a method). Stika applies the ordinary ML engineering
loop to it — with the vocabulary ML engineers already use.

```text
task & metric  ->  eval set  ->  baseline
                                    │
        ┌───────────────────────────┘
        ▼
   hypothesis  ->  experiment  ->  result  ->  experiment log
   (expected      (candidate vs.   (kept /       (append-only,
    effect)        baseline, same   discarded /   committed)
                   conditions)      inconclusive)
        ▲                                │
        └──── error analysis ────────────┘        kept -> promote
```

- **Hypothesis** — "we expect change X to improve metric Y." A branch plus a
  one-line statement. Not every change needs a long rationale; every change
  gets a row in the log.
- **Experiment** — the eval set run for baseline and candidate under the same
  harness, model, and environment.
- **Result** — kept, discarded, or inconclusive. Negative results stay in the
  log; they are knowledge.
- **Experiment log** — one committed text file per skill: commit, hypothesis,
  primary metric, cost, result. Raw traces go to local MLflow, linked by run.

## Two Entry Points, One Loop
1. **Existing skill, observed failure** — error analysis: the failure becomes
   an eval case, a hypothesis follows, an experiment tests it.
2. **New skill, stated goal** — a new project: define task and metric, build
   the eval set, establish a baseline, iterate hypotheses.

## Architecture Goal: Simple Core, Highly Adaptable
Skills span wildly different domains; metrics, graders, and task definitions
are skill-specific. Stika therefore keeps a minimal core and pushes everything
skill-specific into configuration in the skill repository:

- **Core (Stika owns):** skill under Git, eval set with one primary metric,
  a runner executing baseline and candidate under identical conditions,
  the experiment log, universal secondary metrics (cost, tokens, latency,
  crash rate).
- **Per skill (config, not code):** task definition, cases, graders, primary
  metric, gates.

Stika defines the contract, not the content.

## Value
- Pin the skill source and its tool environment; record harness and model
- Compare candidates fairly under identical conditions
- Keep the full experiment history, including what did not work
- Promote only kept results, with evidence attached

## Users
**Agent Toolsmiths** — engineers maintaining non-trivial agent workflows.
**AI Platform Engineers** — teams managing shared skills, evaluations, and
promotion.

## Competitive Position
Existing tools optimize discovery, installation, updates, and distribution.
**Stika starts where installation ends:** controlled experiments and a
recorded improvement history.

## v0.1
Goal: validate the loop quickly.

- Python CLI; Guix for the skill's tool environment; Git for source,
  hypotheses, and log; MLflow (optional) for raw traces
- Commands: install/init, inspect, run, hypothesis, evaluate, conclude
  (promote/discard), log

## Deliberately Left Out for Now
- Held-out eval cases and overfitting controls
- Causal analysis of effects (Stika measures effects under controlled
  conditions; it does not prove causes)
- Agent-driven unattended loops (the model is designed to allow it later)

## Later
- Agent-driven hypothesis loop; Nix or other environment backends; MLflow
  optional or replaced; Rust only if distribution or robustness demand it

## Design Principle
**Own the skill lifecycle semantics; reuse infrastructure where possible.
Simple core, highly adaptable.**
