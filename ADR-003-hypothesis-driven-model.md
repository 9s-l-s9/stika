# ADR-003 — Hypothesis-Driven Skill Engineering

**Status:** Accepted

## Context

Stika's workflow was first written as a linear pipeline
(`install -> inspect -> run -> adapt -> evaluate -> promote`). Two real
situations did not fit it cleanly:

1. A user working with a skill in a project notices a failure.
2. A user has a goal and wants to design a new skill for it.

Both are the same activity entered at different points. Several framings
were considered: the scientific method, test-driven development, lean
hypothesis-driven development, A/B experimentation, Toyota Kata / PDCA, and
performance-engineering loops. Mixing their vocabularies produced an
inconsistent model.

## Decision

Stika treats an agent skill as a small ML system and applies the standard
ML engineering loop, using ML engineering vocabulary throughout. Agent
engineering is a subset of ML engineering; no new terminology is invented.

| ML engineering | In Stika |
|---|---|
| Task, defined output | The skill: solves a task, produces a defined artifact or follows a defined method |
| Objective, metrics | One primary metric per skill; universal secondary metrics measured by Stika (cost, tokens, latency, crash rate) |
| Eval set | Eval suite: cases + graders (deterministic, command, human, LLM judge) |
| Baseline | Current state (`main`) |
| Hypothesis | "We expect change X to improve metric Y." A branch `stika/<skill>/<hypothesis>` plus a one-line statement recorded before the run |
| Experiment / run | Eval suite executed for baseline and candidate under identical harness, model, and environment |
| Error analysis | Reading traces of failures; failures become new eval cases |
| Result | Kept, discarded, or inconclusive — all recorded |
| Experiment log | Append-only, committed text file per skill (commit, hypothesis, primary metric, cost, result); raw runs in local MLflow, linked by run id |
| Model selection / release | Promote a kept candidate with its evidence |
| Regression | Suite run on every change |

The two entry points are the two ordinary moments of an ML project:
starting a new one (define task and metric, build eval set, baseline,
iterate) and doing error analysis on an existing one (failure -> case ->
hypothesis -> experiment). After entry, the loop is identical.

Not every change needs an elaborate hypothesis; every change gets a log row.
Rigor is proportional: obvious changes are committed with a regression run
and a row, uncertain ones get a full baseline-vs-candidate experiment.

## Architecture goal: simple core, highly adaptable

Skills differ enormously across domains, so metrics, graders, and task
definitions are necessarily skill-specific. Stika therefore keeps a minimal
core and treats everything skill-specific as configuration in the skill
repository. Stika owns the contract (case shape, grader kinds, metric
name/direction, log format); the skill owns the content. This goal is a
design constraint on every future feature.

## Why not the alternatives

- **Scientific method** — implies null hypotheses, competing explanations,
  and mechanisms. Practical skill changes are usually obvious fixes with an
  uncertain effect; dressing them as science is dishonest. Only one element
  is kept: state the expected effect before running.
- **Test-driven development** — makes the suite the target; a passing suite
  ends the work. Eval cases are instruments that measure a hypothesis, not
  the goal; treating them as the goal overfits the skill to the suite.
- **Lean HDD, A/B testing, Kata, PDCA** — each contributes a useful piece
  (the expected-effect sentence, primary vs. guardrail metrics, the
  expected/actual/learned record) but importing their names produces a
  patchwork. The same pieces exist in ML engineering under one vocabulary.

## Deliberately out of scope for v0.1

- **Held-out cases and overfitting controls.** Most hypotheses are tested a
  handful of times; overfitting becomes relevant only under many iterations
  against one suite (agent-driven mode, platform skills). Left out to keep
  the core simple; revisit when that mode exists.
- **Causal analysis.** Stika measures effects under controlled conditions
  (one change per experiment, same conditions, repetitions). It does not
  claim to prove causes.
- **Agent-driven loops.** The model is deliberately mechanical enough for
  an agent to drive later; not built now.

## Consequences

- One-pager and README describe one loop with two entry points.
- Commands map to the loop: `hypothesis` (create a branch with a stated
  expectation), `evaluate` (run the experiment), `conclude` (record kept /
  discarded / inconclusive; promote on kept), `log` (read the experiment
  log).
- The experiment log is a committed, append-only text file; per-experiment
  scorecards are keyed by hypothesis and commit rather than one file per
  suite. Stika works fully without MLflow; MLflow is optional raw storage.
- Vocabulary in all documentation follows the table above.
